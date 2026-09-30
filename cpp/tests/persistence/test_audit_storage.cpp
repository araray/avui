// Durable Schema 14.2 append-only audit segment tests.
#include <gtest/gtest.h>

#include <atomic>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#if !defined(_WIN32)
#include <sys/stat.h>
#endif

#include <avui/control/audit.hpp>
#include <avui/persistence/audit_storage.hpp>

namespace avui::persistence::test {
namespace {

class TempAuditTree final {
public:
  TempAuditTree() {
    static std::atomic<std::uint64_t> counter{0};
    while (true) {
      const std::filesystem::path candidate =
          std::filesystem::temp_directory_path() /
          ("avui-audit-storage-" + std::to_string(++counter));
      std::error_code error;
      if (std::filesystem::create_directory(candidate, error)) {
        root_ = candidate;
        return;
      }
      if (error && error != std::make_error_code(std::errc::file_exists)) {
        throw std::filesystem::filesystem_error(
            "cannot create audit storage test directory", candidate, error);
      }
    }
  }

  ~TempAuditTree() {
    std::error_code ignored;
    std::filesystem::remove_all(root_, ignored);
  }

  const std::filesystem::path &root() const noexcept { return root_; }

private:
  std::filesystem::path root_;
};

std::string timestamp() { return "2026-09-01T10:14:03.512Z"; }

control::AuditEntry entry(std::uint64_t index) {
  control::AuditEntry value;
  value.session_id = "ses-1";
  value.adapter = "mcp";
  value.client_identity = {"orchestrator", "1", "stdio", "same-user"};
  value.trace_id = "trace-" + std::to_string(index);
  value.event = "operation.invoke";
  value.status = "pending";
  value.payload = {{"arguments", {{"value", index}}}};
  value.operation = "get";
  value.target = "avui://app/demo/model/items";
  value.correlation.tool_call_id = "tool-" + std::to_string(index);
  return value;
}

AuditStorageConfig config(const std::filesystem::path &directory,
                          std::size_t max_records = 10) {
  AuditStorageConfig value;
  value.app = "demo";
  value.state_directory = directory;
  value.max_records = max_records;
  value.max_bytes = 16'384;
  value.max_segment_records = 2;
  value.max_segment_bytes = 8'192;
  value.clock = [] { return UINT64_C(1788258443512); };
  return value;
}

std::vector<std::filesystem::path>
segments(const std::filesystem::path &directory) {
  std::vector<std::filesystem::path> output;
  const std::filesystem::path audit = directory / "audit";
  for (const auto &entry : std::filesystem::directory_iterator(audit)) {
    if (entry.path().extension() == ".jsonl") {
      output.push_back(entry.path());
    }
  }
  std::sort(output.begin(), output.end());
  return output;
}

std::string read_bytes(const std::filesystem::path &path) {
  std::ifstream input(path, std::ios::binary);
  return {std::istreambuf_iterator<char>(input),
          std::istreambuf_iterator<char>()};
}

TEST(PersistenceAuditStorage, AppendOnlySegmentsRecoverAndContinueChains) {
  TempAuditTree temporary;
  std::vector<control::AuditRecord> expected;
  {
    AuditSegmentStore store(config(temporary.root()));
    control::AuditLogOptions options;
    options.timestamp_factory = timestamp;
    options.max_records = 10;
    options.max_bytes = 16'384;
    options.record_sink = [&store](const auto &records) {
      store.append(records);
    };
    control::AuditLog log(std::move(options));
    for (std::uint64_t index = 1; index <= 3; ++index) {
      expected.push_back(log.append(entry(index)));
    }
  }
  const auto paths = segments(temporary.root());
  ASSERT_EQ(paths.size(), 2u);
  const nlohmann::json header =
      nlohmann::json::parse(read_bytes(paths.front()).substr(
          0, read_bytes(paths.front()).find('\n')));
  EXPECT_EQ(header.at("segment").at("schema"),
            nlohmann::json(kAuditLogSchema));
  EXPECT_EQ(header.at("segment").at("segmentId"),
            "seg_00000000000000000001");
  EXPECT_TRUE(header.at("segment").at("prevSegmentDigest").is_null());
#if !defined(_WIN32)
  struct stat status {};
  ASSERT_EQ(::stat((temporary.root() / "audit").c_str(), &status), 0);
  EXPECT_EQ(status.st_mode & 0777, 0700);
  for (const auto &path : paths) {
    ASSERT_EQ(::stat(path.c_str(), &status), 0);
    EXPECT_EQ(status.st_mode & 0777, 0600);
  }
#endif

  {
    AuditSegmentStore recovered(config(temporary.root()));
    const auto recovered_records = recovered.records();
    ASSERT_EQ(recovered_records.size(), expected.size());
    for (std::size_t index = 0; index < expected.size(); ++index) {
      EXPECT_EQ(recovered_records[index].to_json(), expected[index].to_json());
    }
    control::AuditLogOptions options;
    options.timestamp_factory = timestamp;
    options.initial_records = recovered_records;
    options.record_sink = [&recovered](const auto &records) {
      recovered.append(records);
    };
    options.max_records = 10;
    options.max_bytes = 16'384;
    control::AuditLog log(std::move(options));
    const auto next = log.append(entry(4));
    EXPECT_EQ(next.record_id, "aud_4");
    EXPECT_EQ(next.sequence, 4u);
  }

  AuditSegmentStore final(config(temporary.root()));
  ASSERT_EQ(final.count(), 4u);
  EXPECT_EQ(final.records().back().record_id, "aud_4");
}

TEST(PersistenceAuditStorage, RetentionMarkerPrecedesSegmentRetirement) {
  TempAuditTree temporary;
  {
    AuditSegmentStore store(config(temporary.root(), 3));
    control::AuditLogOptions options;
    options.timestamp_factory = timestamp;
    options.record_sink = [&store](const auto &records) {
      store.append(records);
    };
    options.max_records = 3;
    options.max_bytes = 16'384;
    control::AuditLog log(std::move(options));
    for (std::uint64_t index = 1; index <= 4; ++index) {
      log.append(entry(index));
    }
    const auto retained = store.records();
    ASSERT_EQ(retained.size(), 3u);
    EXPECT_EQ(retained[0].record_id, "aud_3");
    EXPECT_EQ(retained[1].record_id, "aud_4");
    EXPECT_EQ(retained[2].record_id, "aud_5");
    EXPECT_EQ(retained[2].event, "replay.marker");
  }
  AuditSegmentStore recovered(config(temporary.root(), 3));
  ASSERT_EQ(recovered.count(), 3u);
  EXPECT_EQ(recovered.records().back().status, "retention-evicted");
}

TEST(PersistenceAuditStorage, RejectsTamperingAndConcurrentWriter) {
  TempAuditTree temporary;
  auto store = std::make_unique<AuditSegmentStore>(config(temporary.root()));
  EXPECT_THROW((void)AuditSegmentStore(config(temporary.root())),
               AuditStorageError);
  control::AuditLogOptions options;
  options.timestamp_factory = timestamp;
  options.max_records = 10;
  options.max_bytes = 16'384;
  options.record_sink = [&store](const auto &records) {
    store->append(records);
  };
  control::AuditLog log(std::move(options));
  log.append(entry(1));
  store.reset();

  const auto path = segments(temporary.root()).front();
  std::string payload = read_bytes(path);
  const std::size_t trace = payload.find("trace-1");
  ASSERT_NE(trace, std::string::npos);
  payload.replace(trace, 7, "trace-x");
  std::ofstream output(path, std::ios::binary | std::ios::trunc);
  output << payload;
  output.close();
  EXPECT_THROW((void)AuditSegmentStore(config(temporary.root())),
               AuditStorageError);
}

TEST(PersistenceAuditStorage, RejectsEmptyAppendAndClosedUse) {
  TempAuditTree temporary;
  AuditSegmentStore store(config(temporary.root()));
  EXPECT_THROW(store.append({}), std::invalid_argument);
  store.close();
  control::AuditLogOptions options;
  options.timestamp_factory = timestamp;
  control::AuditLog log(std::move(options));
  const control::AuditRecord record = log.append(entry(1));
  EXPECT_THROW(store.append({record}), AuditStorageError);
}

} // namespace
} // namespace avui::persistence::test
