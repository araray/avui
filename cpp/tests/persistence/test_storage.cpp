// Durable storage, lock, recovery, and coalescing — AVUI-SER-009…013/027.
#include <gtest/gtest.h>

#include <atomic>
#include <cstdint>
#include <algorithm>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <optional>
#include <stdexcept>
#include <string>
#include <system_error>

#if !defined(_WIN32)
#include <sys/stat.h>
#endif

#include <avui/persistence/storage.hpp>

namespace {

using avui::persistence::LoadSource;
using avui::persistence::MultiInstancePolicy;
using avui::persistence::SnapshotEnvelope;
using avui::persistence::SnapshotPaths;
using avui::persistence::SnapshotSaveCoalescer;
using avui::persistence::SnapshotSection;
using avui::persistence::SnapshotStorageConfig;
using avui::persistence::SnapshotStore;
using avui::persistence::StorageDiagnosticCode;
using avui::persistence::StorageEnvironment;
using avui::persistence::StorageFaultStep;
using avui::persistence::StoragePlatform;
using avui::persistence::WriteResult;
using avui::persistence::WriteStatus;

class TempTree final {
public:
  TempTree() {
    static std::atomic<std::uint64_t> counter{0};
    while (true) {
      const std::filesystem::path candidate =
          std::filesystem::temp_directory_path() /
          ("avui-storage-" + std::to_string(++counter));
      std::error_code error;
      if (std::filesystem::create_directory(candidate, error)) {
        root_ = candidate;
        return;
      }
      if (error && error != std::make_error_code(std::errc::file_exists)) {
        throw std::filesystem::filesystem_error(
            "cannot create storage test directory", candidate, error);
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

SnapshotEnvelope sample(std::string identifier, std::string payload = "value") {
  SnapshotEnvelope value;
  value.snapshot_id = std::move(identifier);
  value.app = "demo";
  value.created_ms = 1;
  value.app_version = "1.0.0";
  value.sections.emplace(
      "state", SnapshotSection{"avui.state/v1", 1, {{"value", payload}}});
  return value;
}

SnapshotStorageConfig config(const std::filesystem::path &state_path,
                             std::string instance = "instance-a") {
  SnapshotStorageConfig value;
  value.app = "demo";
  value.instance_id = std::move(instance);
  value.state_path = state_path;
  return value;
}

std::string read_bytes(const std::filesystem::path &path) {
  std::ifstream input(path, std::ios::binary);
  if (!input) {
    throw std::runtime_error("cannot read storage test file");
  }
  return {std::istreambuf_iterator<char>(input),
          std::istreambuf_iterator<char>()};
}

void write_bytes(const std::filesystem::path &path, std::string_view bytes) {
  std::ofstream output(path, std::ios::binary | std::ios::trunc);
  output.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
  if (!output) {
    throw std::runtime_error("cannot write storage test file");
  }
}

std::vector<StorageDiagnosticCode>
codes(const std::vector<avui::persistence::StorageDiagnostic> &diagnostics) {
  std::vector<StorageDiagnosticCode> selected;
  for (const auto &item : diagnostics) {
    selected.push_back(item.code);
  }
  return selected;
}

TEST(PersistenceStorage, ResolvesPlatformDefaultsAndExplicitOverride) {
#if defined(_WIN32)
  const std::filesystem::path home = LR"(C:\Users\me)";
  const std::filesystem::path state = LR"(C:\state)";
  const std::filesystem::path local = LR"(C:\LocalAppData)";
#else
  const std::filesystem::path home = "/home/user";
  const std::filesystem::path state = "/state";
  const std::filesystem::path local = "/LocalAppData";
#endif
  StorageEnvironment environment{home, state, local};
  const SnapshotPaths xdg = avui::persistence::resolve_snapshot_paths(
      "demo", StoragePlatform::Xdg, environment);
  EXPECT_EQ(xdg.directory, state / "avui" / "demo");
  EXPECT_EQ(xdg.primary.filename(), "demo.snapshot.json");
  EXPECT_EQ(xdg.backup.filename(), "demo.snapshot.json.bak");
  EXPECT_EQ(xdg.lock.filename(), "demo.lock");

  environment.xdg_state_home.reset();
  EXPECT_EQ(avui::persistence::resolve_snapshot_paths(
                "demo", StoragePlatform::Xdg, environment)
                .directory,
            home / ".local" / "state" / "avui" / "demo");
  EXPECT_EQ(avui::persistence::resolve_snapshot_paths(
                "demo", StoragePlatform::Macos, environment)
                .directory,
            home / "Library" / "Application Support" / "avui" / "demo");
  EXPECT_EQ(avui::persistence::resolve_snapshot_paths(
                "demo", StoragePlatform::Windows, environment)
                .directory,
            local / "avui" / "demo");

  const std::filesystem::path saved_home = environment.home;
  environment.home = "unused-relative-home";
  EXPECT_EQ(avui::persistence::resolve_snapshot_paths(
                "demo", StoragePlatform::Windows, environment)
                .directory,
            local / "avui" / "demo");
  environment.xdg_state_home = state;
  EXPECT_EQ(avui::persistence::resolve_snapshot_paths(
                "demo", StoragePlatform::Xdg, environment)
                .directory,
            state / "avui" / "demo");
  environment.home = saved_home;
  environment.xdg_state_home.reset();

  TempTree temporary;
  const std::filesystem::path custom = temporary.root() / "custom.json";
  const SnapshotPaths explicit_paths =
      avui::persistence::resolve_snapshot_paths("demo", custom);
  EXPECT_EQ(explicit_paths.primary, custom);
  EXPECT_EQ(explicit_paths.backup, temporary.root() / "custom.json.bak");
  EXPECT_EQ(explicit_paths.lock, temporary.root() / "demo.lock");
  EXPECT_THROW(
      (void)avui::persistence::resolve_snapshot_paths("../escape", custom),
      std::invalid_argument);

  environment.xdg_state_home = "relative";
  EXPECT_THROW((void)avui::persistence::resolve_snapshot_paths(
                   "demo", StoragePlatform::Xdg, environment),
               std::invalid_argument);
  environment.xdg_state_home.reset();
  environment.home = "relative";
  EXPECT_THROW((void)avui::persistence::resolve_snapshot_paths(
                   "demo", StoragePlatform::Xdg, environment),
               std::invalid_argument);
  EXPECT_THROW((void)avui::persistence::resolve_snapshot_paths(
                   "demo", static_cast<StoragePlatform>(255), environment),
               std::invalid_argument);
}

TEST(PersistenceStorage, WritesAtomicallyBacksUpAndFallsBack) {
  TempTree temporary;
  SnapshotStore store(config(temporary.root() / "state.json"));
  ASSERT_TRUE(store.active());
  EXPECT_TRUE(store.shared());
  ASSERT_TRUE(store.write(sample("one")).written());
  const std::string first = read_bytes(store.paths().primary);
  EXPECT_FALSE(std::filesystem::exists(store.paths().backup));
  ASSERT_TRUE(store.write(sample("two")).written());
  EXPECT_NE(read_bytes(store.paths().primary), first);
  EXPECT_EQ(read_bytes(store.paths().backup), first);

  const auto loaded = store.load();
  ASSERT_EQ(loaded.source, LoadSource::Primary);
  ASSERT_TRUE(loaded.snapshot.has_value());
  EXPECT_EQ(loaded.snapshot->snapshot_id, "two");

  write_bytes(store.paths().primary, "corrupt");
  const auto fallback = store.load();
  ASSERT_EQ(fallback.source, LoadSource::Backup);
  ASSERT_TRUE(fallback.snapshot.has_value());
  EXPECT_EQ(fallback.snapshot->snapshot_id, "one");
  EXPECT_EQ(codes(fallback.diagnostics),
            (std::vector<StorageDiagnosticCode>{
                StorageDiagnosticCode::PrimaryInvalid,
                StorageDiagnosticCode::BackupFallback}));

  write_bytes(store.paths().backup, "also-corrupt");
  const auto failed = store.load();
  EXPECT_EQ(failed.source, LoadSource::None);
  EXPECT_FALSE(failed.snapshot.has_value());
  EXPECT_EQ(codes(failed.diagnostics),
            (std::vector<StorageDiagnosticCode>{
                StorageDiagnosticCode::PrimaryInvalid,
                StorageDiagnosticCode::BackupInvalid}));

#if !defined(_WIN32)
  struct stat status {};
  ASSERT_EQ(::stat(store.paths().directory.c_str(), &status), 0);
  EXPECT_EQ(status.st_mode & 0777, 0700);
  for (const auto &path :
       {store.paths().primary, store.paths().backup, store.paths().lock}) {
    ASSERT_EQ(::stat(path.c_str(), &status), 0);
    EXPECT_EQ(status.st_mode & 0777, 0600);
  }
#endif
  EXPECT_EQ(read_bytes(store.paths().lock), "instance-a\n");
}

TEST(PersistenceStorage, OversizeRefusalPreservesPrimaryAndBackup) {
  TempTree temporary;
  SnapshotStorageConfig selected = config(temporary.root() / "state.json");
  selected.max_size_bytes = 1024;
  SnapshotStore store(std::move(selected));
  ASSERT_TRUE(store.write(sample("one")).written());
  ASSERT_TRUE(store.write(sample("two")).written());
  const std::string primary = read_bytes(store.paths().primary);
  const std::string backup = read_bytes(store.paths().backup);

  const WriteResult result =
      store.write(sample("huge", std::string(4096, 'x')));
  EXPECT_EQ(result.status, WriteStatus::Oversize);
  EXPECT_GT(result.serialized_size, 1024u);
  ASSERT_EQ(result.diagnostics.size(), 1u);
  EXPECT_EQ(result.diagnostics.front().code, StorageDiagnosticCode::Oversize);
  EXPECT_EQ(read_bytes(store.paths().primary), primary);
  EXPECT_EQ(read_bytes(store.paths().backup), backup);
}

TEST(PersistenceStorage, FaultInjectionNeverExposesPartialSnapshot) {
  TempTree temporary;
  std::optional<StorageFaultStep> selected_step;
  SnapshotStorageConfig selected = config(temporary.root() / "state.json");
  selected.fault_injector = [&selected_step](StorageFaultStep step) {
    if (selected_step == step) {
      throw std::system_error(std::make_error_code(std::errc::io_error),
                              "injected storage failure");
    }
  };
  SnapshotStore store(std::move(selected));
  ASSERT_TRUE(store.write(sample("one")).written());
  ASSERT_TRUE(store.write(sample("two")).written());
  const std::string primary_two = read_bytes(store.paths().primary);
  const std::string backup_one = read_bytes(store.paths().backup);

  selected_step = StorageFaultStep::BeforeBackupReplace;
  EXPECT_EQ(store.write(sample("three")).status, WriteStatus::Failed);
  EXPECT_EQ(read_bytes(store.paths().primary), primary_two);
  EXPECT_EQ(read_bytes(store.paths().backup), backup_one);

  selected_step = StorageFaultStep::BeforePrimaryReplace;
  EXPECT_EQ(store.write(sample("three")).status, WriteStatus::Failed);
  EXPECT_EQ(read_bytes(store.paths().primary), primary_two);
  EXPECT_EQ(avui::persistence::decode_snapshot(read_bytes(store.paths().backup),
                                               "demo")
                .snapshot_id,
            "two");
  for (const auto &entry :
       std::filesystem::directory_iterator(temporary.root())) {
    EXPECT_EQ(entry.path().filename().string().find(".tmp-"),
              std::string::npos);
  }
}

TEST(PersistenceStorage, LockContentionDisablesOrIsolatesInstance) {
  TempTree temporary;
  const std::filesystem::path state_path = temporary.root() / "state.json";
  SnapshotStore first(config(state_path, "first"));
  SnapshotStore disabled(config(state_path, "second"));
  SnapshotStorageConfig isolated_config = config(state_path, "third");
  isolated_config.multi_instance = MultiInstancePolicy::PerInstance;
  SnapshotStore isolated(isolated_config);
  SnapshotStore duplicate(std::move(isolated_config));

  EXPECT_TRUE(first.active());
  EXPECT_TRUE(first.shared());
  EXPECT_FALSE(disabled.active());
  EXPECT_EQ(disabled.write(sample("disabled")).status, WriteStatus::Disabled);
  EXPECT_EQ(disabled.load().source, LoadSource::None);
  ASSERT_TRUE(isolated.active());
  EXPECT_FALSE(isolated.shared());
  EXPECT_EQ(isolated.paths().primary.filename(), "state.third.json");
  EXPECT_TRUE(isolated.write(sample("third")).written());
  EXPECT_FALSE(duplicate.active());
  ASSERT_FALSE(duplicate.diagnostics().empty());
  // Windows appends an informational PermissionGap note after the
  // disable reason, so the reason is located by value, not position.
  EXPECT_NE(std::find_if(duplicate.diagnostics().begin(),
                         duplicate.diagnostics().end(),
                         [](const avui::persistence::StorageDiagnostic &entry) {
                           return entry.code ==
                                  StorageDiagnosticCode::PersistenceDisabled;
                         }),
            duplicate.diagnostics().end());
}

TEST(PersistenceStorage, ConfigurationRejectsUnknownPolicyAndUnsafeIds) {
  TempTree temporary;
  SnapshotStorageConfig invalid = config(temporary.root() / "state.json");
  invalid.multi_instance = static_cast<MultiInstancePolicy>(255);
  EXPECT_THROW((void)SnapshotStore(std::move(invalid)), std::invalid_argument);
  EXPECT_THROW(
      (void)SnapshotStore(config(temporary.root() / "state.json", "../unsafe")),
      std::invalid_argument);
}

TEST(PersistenceStorage, CoalescerUsesLatestStateAndFlushesCleanExit) {
  std::vector<std::string> written;
  SnapshotSaveCoalescer coalescer([&written](const SnapshotEnvelope &snapshot) {
    written.push_back(snapshot.snapshot_id);
    return WriteResult{WriteStatus::Written, 0, {}};
  });
  coalescer.notify(sample("one"), 0);
  ASSERT_TRUE(coalescer.due_ms().has_value());
  EXPECT_EQ(*coalescer.due_ms(), 5000u);
  coalescer.notify(sample("two"), 1000);
  EXPECT_EQ(*coalescer.due_ms(), 5000u);
  EXPECT_FALSE(coalescer.poll(4999).has_value());
  const auto result = coalescer.poll(5000);
  ASSERT_TRUE(result.has_value());
  EXPECT_TRUE(result->written());
  EXPECT_EQ(written, (std::vector<std::string>{"two"}));

  coalescer.notify(sample("three"), 5100);
  const auto flushed = coalescer.flush_clean_exit(5101);
  ASSERT_TRUE(flushed.has_value());
  EXPECT_TRUE(flushed->written());
  EXPECT_EQ(written, (std::vector<std::string>{"two", "three"}));
  EXPECT_FALSE(coalescer.pending());
  EXPECT_EQ(coalescer.attempts(), 2u);
  EXPECT_THROW((void)SnapshotSaveCoalescer(
                   [](const SnapshotEnvelope &) { return WriteResult{}; }, 999),
               std::invalid_argument);
  EXPECT_THROW((void)coalescer.poll(5000), std::invalid_argument);
}

} // namespace
