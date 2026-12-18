// Append-only, digest-chained durable storage for avui.audit/v1 records.
#pragma once

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <avui/control/audit.hpp>
#include <avui/core/error.hpp>

namespace avui::persistence {

inline constexpr std::string_view kAuditLogSchema = "avui.auditlog/v1";
inline constexpr std::size_t kDefaultMaximumAuditSegmentRecords = 512;
inline constexpr std::size_t kDefaultMaximumAuditSegmentBytes =
    4u * 1024u * 1024u;
inline constexpr std::size_t kMinimumMaximumAuditSegmentBytes = 4'096;

class AuditStorageError : public Error {
public:
  explicit AuditStorageError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "io.persistence_error";
            options.category = ErrorCategory::Io;
            options.scope = ErrorScope::Provider;
            options.remediation = "Correct the snapshot or storage operation and retry safely.";
            return options;
        }()) {}
};

struct AuditStorageConfig {
  std::string app;
  std::filesystem::path state_directory;
  std::size_t max_records = control::kDefaultMaximumAuditRecords;
  std::size_t max_bytes = control::kDefaultMaximumAuditBytes;
  std::size_t max_segment_records = kDefaultMaximumAuditSegmentRecords;
  std::size_t max_segment_bytes = kDefaultMaximumAuditSegmentBytes;
  std::function<std::uint64_t()> clock;
};

class AuditSegmentStore final {
public:
  explicit AuditSegmentStore(AuditStorageConfig config);
  ~AuditSegmentStore();

  AuditSegmentStore(const AuditSegmentStore &) = delete;
  AuditSegmentStore &operator=(const AuditSegmentStore &) = delete;
  AuditSegmentStore(AuditSegmentStore &&) noexcept;
  AuditSegmentStore &operator=(AuditSegmentStore &&) noexcept;

  const std::filesystem::path &directory() const noexcept;
  std::vector<control::AuditRecord> records() const;
  std::size_t count() const noexcept;
  std::size_t retained_bytes() const noexcept;

  void append(const std::vector<control::AuditRecord> &records);
  void close() noexcept;

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

} // namespace avui::persistence
