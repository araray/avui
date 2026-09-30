// Focused tests for the shipped observability exporter artifacts — the
// C++ parity of python/tests/test_observability_exporters.py.

#include <avui/observability/exporters.hpp>

#include <atomic>
#include <filesystem>
#include <fstream>
#include <string>
#include <system_error>
#include <vector>

#include <gtest/gtest.h>
#include <nlohmann/json.hpp>

#include <avui/control/audit.hpp>
#include <avui/observability/fields.hpp>
#include <avui/plugins/entry.hpp>
#include <avui/plugins/registry.hpp>

namespace {

using namespace avui;
using control::AuditClientIdentity;
using control::AuditEntry;
using control::AuditLog;
using control::AuditLogOptions;
using observability::ObservabilityError;

class TempDir final {
public:
  TempDir() {
    static std::atomic<std::uint64_t> counter{0};
    while (true) {
      const std::filesystem::path candidate =
          std::filesystem::temp_directory_path() /
          ("avui-exporter-test-" + std::to_string(++counter));
      std::error_code error;
      if (std::filesystem::create_directory(candidate, error)) {
        root_ = candidate;
        return;
      }
      if (error && error != std::make_error_code(std::errc::file_exists)) {
        throw std::filesystem::filesystem_error(
            "cannot create exporter test directory", candidate, error);
      }
    }
  }

  ~TempDir() {
    std::error_code error;
    std::filesystem::remove_all(root_, error);
  }

  const std::filesystem::path &root() const noexcept { return root_; }

private:
  std::filesystem::path root_;
};

AuditClientIdentity identity() {
  AuditClientIdentity selected;
  selected.name = "exporter-test";
  selected.version = "1.0.0";
  selected.transport = "local";
  selected.origin = "test";
  return selected;
}

AuditEntry entry(const std::string &event) {
  AuditEntry selected;
  selected.session_id = "internal";
  selected.adapter = "host";
  selected.client_identity = identity();
  selected.trace_id = "trace-export-1";
  selected.event = event;
  selected.operation = "app.quit";
  selected.status = "ok";
  return selected;
}

AuditLog log_with_sink(control::AuditRecordSink sink) {
  AuditLogOptions options;
  options.record_sink = std::move(sink);
  return AuditLog(std::move(options));
}

std::vector<std::string> read_lines(const std::filesystem::path &path) {
  std::ifstream stream(path);
  std::vector<std::string> lines;
  std::string line;
  while (std::getline(stream, line)) {
    if (!line.empty()) {
      lines.push_back(line);
    }
  }
  return lines;
}

TEST(ShippedExporters, JsonlSinkWritesCanonicalLinesAndAppends) {
  TempDir dir;
  const std::filesystem::path destination = dir.root() / "audit-export.jsonl";
  AuditLog log =
      log_with_sink(observability::make_jsonl_audit_sink(destination));
  const control::AuditRecord first = log.append(entry("operation.invoke"));
  const control::AuditRecord second = log.append(entry("operation.result"));
  const std::vector<std::string> lines = read_lines(destination);
  ASSERT_EQ(lines.size(), 2U);
  EXPECT_EQ(lines[0], first.to_json().dump());
  EXPECT_EQ(lines[1], second.to_json().dump());
}

TEST(ShippedExporters, JsonlSinkValidatesDestinationBeforeFirstRecord) {
  TempDir dir;
  EXPECT_THROW(
      observability::make_jsonl_audit_sink(dir.root() / "missing" / "out.jsonl"),
      ObservabilityError);
  EXPECT_THROW(observability::make_jsonl_audit_sink(dir.root()),
               ObservabilityError);
  EXPECT_THROW(observability::make_jsonl_audit_sink(std::filesystem::path()),
               ObservabilityError);
}

TEST(ShippedExporters, BuiltinExporterRegistersThroughTheSeam) {
  TempDir dir;
  const std::filesystem::path destination = dir.root() / "shipped.jsonl";
  plugins::PluginRegistrySet registries;
  const plugins::RegistrationResult result =
      observability::register_builtin_audit_exporters(registries, destination);
  ASSERT_TRUE(result.ok) << result.diagnostic;
  const plugins::RegisteredEntry *slot = registries.serializers().lookup(
      observability::kJsonlAuditExporterName);
  ASSERT_NE(slot, nullptr);
  EXPECT_EQ(slot->entry.origin.package, "avui-core");
  EXPECT_EQ(slot->entry.kind, plugins::RegistryKind::Serializers);

  AuditLog log = log_with_sink(
      observability::attach_audit_sink(registries,
                                       observability::kJsonlAuditExporterName));
  const control::AuditRecord record = log.append(entry("operation.invoke"));
  const std::vector<std::string> lines = read_lines(destination);
  ASSERT_EQ(lines.size(), 1U);
  EXPECT_EQ(lines[0], record.to_json().dump());
}

TEST(ShippedExporters, AttachHonorsLifecycleStateAndRefusesUnknown) {
  TempDir dir;
  plugins::PluginRegistrySet registries;
  observability::register_builtin_audit_exporters(
      registries, dir.root() / "shipped.jsonl");
  EXPECT_THROW(
      observability::attach_audit_sink(registries, "serializer:absent.sink"),
      ObservabilityError);

  ASSERT_TRUE(registries.serializers()
                  .disable(observability::kJsonlAuditExporterName, "operator")
                  .ok);
  EXPECT_THROW(
      observability::attach_audit_sink(registries,
                                       observability::kJsonlAuditExporterName),
      ObservabilityError);
  ASSERT_TRUE(registries.serializers()
                  .enable(observability::kJsonlAuditExporterName)
                  .ok);
  EXPECT_NO_THROW(
      observability::attach_audit_sink(registries,
                                       observability::kJsonlAuditExporterName));
}

TEST(ShippedExporters, FactoryValidatesDestinationOnResolution) {
  TempDir dir;
  plugins::PluginRegistrySet registries;
  observability::register_builtin_audit_exporters(
      registries, dir.root() / "missing" / "out.jsonl");
  EXPECT_THROW(
      observability::attach_audit_sink(registries,
                                       observability::kJsonlAuditExporterName),
      ObservabilityError);
}

} // namespace
