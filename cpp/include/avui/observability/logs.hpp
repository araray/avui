// The structured log signal of Table 14.20 (AVUI-OBS-001). Named log
// categories carry per-category levels, structured sanitized fields, and
// sampling for the high-frequency `render`/`input` categories; every
// category owns one bounded ring (default 4,096 entries) with visible
// eviction accounting. No sink writes to stdout/stderr: publication to
// sinks is writer-owned (`ObservabilitySession::publish`) and sinks are
// injected, so a terminal backend can never have its frame corrupted by
// observability output.
//
// Parity contract with python/avui/observability/logs.py: identical closed
// category/level sets, identical bounds, identical sampling semantics.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <mutex>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/redaction.hpp>
#include <avui/observability/fields.hpp>

namespace avui::observability {

inline constexpr std::size_t kLogMessageMaxBytes = 512;
inline constexpr std::size_t kLogFieldCountMax = 16;
inline constexpr std::size_t kLogFieldKeyMaxBytes = 64;
inline constexpr std::size_t kLogFieldValueMaxBytes = 256;
inline constexpr std::size_t kDefaultLogRingCapacity = 4096;
inline constexpr std::size_t kMaxLogRingCapacity = 65536;

enum class LogLevel : std::uint8_t {
  Debug,
  Info,
  Warning,
  Error,
};

// Closed named-logger set of Table 14.20 (AVUI-OBS-001).
enum class LogCategory : std::uint8_t {
  Lifecycle,
  Input,
  Event,
  Command,
  Focus,
  Layout,
  Render,
  Backend,
  Provider,
  Binding,
  Config,
  Persistence,
  Plugin,
  Performance,
};

std::string_view to_string(LogLevel level);
std::string_view to_string(LogCategory category); // full "avui.lifecycle" name

// Closed-grammar parsers; throw `ObservabilityError` on any other input.
LogLevel log_level_from_string(std::string_view text);
LogCategory log_category_from_string(std::string_view text);

// Severity rank: debug < info < warning < error.
int level_rank(LogLevel level);

const std::vector<LogCategory> &log_categories();
const std::vector<LogCategory> &sampling_categories(); // render, input
LogLevel default_log_level();

struct LogRecord {
  LogCategory category = LogCategory::Lifecycle;
  LogLevel level = LogLevel::Info;
  std::int64_t timestamp_ms = 0;
  std::uint64_t sequence = 0;
  std::string message;
  nlohmann::json fields = nlohmann::json::object(); // bounded scalar values
  std::uint64_t fields_overflow = 0;
};

// One bounded per-category ring with deterministic eviction accounting.
// Ingestion is thread-safe.
class LogRing {
public:
  explicit LogRing(std::size_t capacity);

  std::size_t capacity() const { return capacity_; }

  std::uint64_t next_sequence();

  // Retain `record`; return the number of older entries evicted.
  std::uint64_t append(const LogRecord &record);

  std::vector<LogRecord> entries() const;
  std::size_t size() const;

private:
  std::size_t capacity_;
  mutable std::mutex mutex_;
  std::deque<LogRecord> entries_;
  std::uint64_t sequence_ = 0;
};

// Validate and bound one log message to the closed message domain.
std::string prepare_message(std::string_view message);

// Prepare one already-validated emission into its retained form.
LogRecord build_log_record(LogCategory category, LogLevel level,
                           std::int64_t timestamp_ms, std::uint64_t sequence,
                           std::string_view message,
                           const nlohmann::json &fields,
                           const data::Redactor &redactor);

} // namespace avui::observability
