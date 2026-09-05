// The structured log signal of Table 14.20 — see logs.hpp.
#include <avui/observability/logs.hpp>

#include <map>

namespace avui::observability {
namespace {

constexpr std::string_view kLevelNames[] = {"debug", "info", "warning",
                                            "error"};

constexpr std::string_view kCategoryNames[] = {
    "avui.lifecycle", "avui.input",       "avui.event",  "avui.command",
    "avui.focus",     "avui.layout",      "avui.render", "avui.backend",
    "avui.provider",  "avui.binding",     "avui.config", "avui.persistence",
    "avui.plugin",    "avui.performance",
};

constexpr LogLevel kLevelValues[] = {LogLevel::Debug, LogLevel::Info,
                                     LogLevel::Warning, LogLevel::Error};

constexpr LogCategory kCategoryValues[] = {
    LogCategory::Lifecycle, LogCategory::Input,       LogCategory::Event,
    LogCategory::Command,   LogCategory::Focus,       LogCategory::Layout,
    LogCategory::Render,    LogCategory::Backend,     LogCategory::Provider,
    LogCategory::Binding,   LogCategory::Config,      LogCategory::Persistence,
    LogCategory::Plugin,    LogCategory::Performance,
};

} // namespace

std::string_view to_string(LogLevel level) {
  return kLevelNames[static_cast<std::size_t>(level)];
}

std::string_view to_string(LogCategory category) {
  return kCategoryNames[static_cast<std::size_t>(category)];
}

LogLevel log_level_from_string(std::string_view text) {
  for (std::size_t index = 0; index < 4; ++index) {
    if (kLevelNames[index] == text) {
      return kLevelValues[index];
    }
  }
  throw ObservabilityError("log level must be a closed LogLevel name");
}

LogCategory log_category_from_string(std::string_view text) {
  for (std::size_t index = 0; index < 14; ++index) {
    if (kCategoryNames[index] == text) {
      return kCategoryValues[index];
    }
  }
  throw ObservabilityError("log category must be a closed LogCategory name");
}

int level_rank(LogLevel level) { return static_cast<int>(level); }

const std::vector<LogCategory> &log_categories() {
  static const std::vector<LogCategory> categories(kCategoryValues,
                                                   kCategoryValues + 14);
  return categories;
}

const std::vector<LogCategory> &sampling_categories() {
  // High-frequency categories of Table 14.20 (`render`, `input`).
  static const std::vector<LogCategory> categories = {LogCategory::Render,
                                                      LogCategory::Input};
  return categories;
}

LogLevel default_log_level() { return LogLevel::Info; }

LogRing::LogRing(std::size_t capacity) : capacity_(capacity) {
  if (capacity == 0 || capacity > kMaxLogRingCapacity) {
    throw ObservabilityError(
        "log ring capacity is outside the closed domain [1, 65536]");
  }
}

std::uint64_t LogRing::next_sequence() {
  const std::lock_guard<std::mutex> lock(mutex_);
  return ++sequence_;
}

std::uint64_t LogRing::append(const LogRecord &record) {
  const std::lock_guard<std::mutex> lock(mutex_);
  const std::size_t before = entries_.size();
  entries_.push_back(record);
  if (entries_.size() > capacity_) {
    entries_.pop_front();
  }
  return before + 1 - entries_.size();
}

std::vector<LogRecord> LogRing::entries() const {
  const std::lock_guard<std::mutex> lock(mutex_);
  return {entries_.begin(), entries_.end()};
}

std::size_t LogRing::size() const {
  const std::lock_guard<std::mutex> lock(mutex_);
  return entries_.size();
}

std::string prepare_message(std::string_view message) {
  return sanitize_single_line(message, kLogMessageMaxBytes, "message");
}

LogRecord build_log_record(LogCategory category, LogLevel level,
                           std::int64_t timestamp_ms, std::uint64_t sequence,
                           std::string_view message,
                           const nlohmann::json &fields,
                           const data::Redactor &redactor) {
  auto [prepared, overflow] =
      prepare_log_fields(fields, redactor, kLogFieldKeyMaxBytes,
                         kLogFieldValueMaxBytes, kLogFieldCountMax);
  LogRecord record;
  record.category = category;
  record.level = level;
  record.timestamp_ms = timestamp_ms;
  record.sequence = sequence;
  record.message = prepare_message(message);
  record.fields = std::move(prepared);
  record.fields_overflow = overflow;
  return record;
}

} // namespace avui::observability
