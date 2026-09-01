// Safe model export — AVUI-SER-014…018/028.
#pragma once

#include <cstdint>
#include <filesystem>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/redaction.hpp>

namespace avui {
class ThreadExecutor;
}

namespace avui::persistence {

enum class ExportFormat : std::uint8_t {
  Csv,
  Tsv,
  Json,
  Jsonl,
  Markdown,
  Text,
};

enum class ExportScope : std::uint8_t { WhatISee, All };

const char *to_string(ExportFormat value) noexcept;
const char *to_string(ExportScope value) noexcept;
bool export_format_from_string(std::string_view value,
                               ExportFormat &output) noexcept;
bool export_scope_from_string(std::string_view value,
                              ExportScope &output) noexcept;

struct ExportRequest {
  ExportFormat format = ExportFormat::Json;
  std::filesystem::path destination;
  ExportScope scope = ExportScope::All;
  bool force = false;
  std::optional<std::string> presentation;

  void validate();
};

struct ExportDataset {
  nlohmann::json records = nlohmann::json::array();
  std::vector<std::string> columns;

  void validate() const;
};

struct ExportRedactionSummary {
  std::uint64_t fields_excluded = 0;
  std::uint64_t values_redacted = 0;

  nlohmann::json to_json() const;
};

struct ExportResult {
  ExportFormat format = ExportFormat::Json;
  std::uint64_t size_bytes = 0;
  std::uint64_t row_count = 0;
  ExportRedactionSummary redaction;

  nlohmann::json to_json() const;
};

struct ExportOperationResult {
  std::string status;
  std::string correlation_id;
  std::optional<ExportResult> result;
  std::optional<std::string> diagnostic;

  void validate() const;
};

struct ExportStart {
  std::string correlation_id;
  std::optional<ExportOperationResult> terminal;

  void validate() const;
};

class ExportService final {
public:
  using Completion = std::function<void(ExportOperationResult)>;

  explicit ExportService(
      std::shared_ptr<ThreadExecutor> executor = nullptr,
      data::RedactionPolicy redaction = {});
  ~ExportService();

  ExportService(const ExportService &) = delete;
  ExportService &operator=(const ExportService &) = delete;

  ExportStart start(ExportRequest request, ExportDataset dataset,
                    std::string correlation_id, Completion completion);
  bool cancel(std::string_view correlation_id, std::string reason = {});
  void close() noexcept;

private:
  struct SharedState;
  std::shared_ptr<SharedState> state_;
  std::shared_ptr<ThreadExecutor> executor_;
  bool owns_executor_ = false;
};

} // namespace avui::persistence
