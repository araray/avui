#include <avui/persistence/crash_report.hpp>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <ctime>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iterator>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string_view>
#include <system_error>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <avui/portable/windows.hpp>
#else
#include <cerrno>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#include <avui/persistence/storage.hpp>
#include <avui/text/sanitize.hpp>

namespace avui::persistence {
namespace {

constexpr std::size_t kMaxTextBytes = 4 * 1024;

std::string bounded_text(std::string_view value,
                         std::size_t maximum = kMaxTextBytes) {
  text::SanitizeOptions options;
  options.control = text::ControlPolicy::Drop;
  std::string safe = text::sanitize(value, options);
  if (safe.size() <= maximum) {
    return safe;
  }
  safe.resize(maximum);
  while (!safe.empty() &&
         (static_cast<unsigned char>(safe.back()) & 0xC0U) == 0x80U) {
    safe.pop_back();
  }
  safe += "…";
  return safe;
}

std::string single_line(std::string_view value, std::size_t maximum = 512) {
  std::string safe = bounded_text(value, maximum);
  std::replace(safe.begin(), safe.end(), '\n', ' ');
  std::replace(safe.begin(), safe.end(), '\r', ' ');
  while (!safe.empty() && safe.back() == ' ') {
    safe.pop_back();
  }
  return safe;
}

void sanitize_json_strings(nlohmann::json &value) {
  if (value.is_object()) {
    nlohmann::json rebuilt = nlohmann::json::object();
    for (auto &[key, child] : value.items()) {
      sanitize_json_strings(child);
      rebuilt[single_line(key, 512)] = std::move(child);
    }
    value = std::move(rebuilt);
    return;
  }
  if (value.is_array()) {
    for (auto &child : value) {
      sanitize_json_strings(child);
    }
    return;
  }
  if (value.is_string()) {
    value = bounded_text(value.get_ref<const std::string &>());
  }
}

std::string utc_now() {
  const auto now = std::chrono::system_clock::now();
  const auto milliseconds = std::chrono::duration_cast<std::chrono::milliseconds>(
                                now.time_since_epoch()) %
                            1000;
  const std::time_t timestamp = std::chrono::system_clock::to_time_t(now);
  std::tm utc{};
#if defined(_WIN32)
  gmtime_s(&utc, &timestamp);
#else
  gmtime_r(&timestamp, &utc);
#endif
  std::ostringstream output;
  output << std::put_time(&utc, "%Y-%m-%dT%H:%M:%S") << '.' << std::setw(3)
         << std::setfill('0') << milliseconds.count() << 'Z';
  return output.str();
}

std::string native_system() {
#if defined(_WIN32)
  return "Windows";
#elif defined(__APPLE__)
  return "macOS";
#elif defined(__linux__)
  return "Linux";
#else
  return "unknown";
#endif
}

nlohmann::json exception_record(const std::exception &error) {
  std::string type = "std::exception";
  if (dynamic_cast<const std::invalid_argument *>(&error) != nullptr) {
    type = "std::invalid_argument";
  } else if (dynamic_cast<const std::out_of_range *>(&error) != nullptr) {
    type = "std::out_of_range";
  } else if (dynamic_cast<const std::logic_error *>(&error) != nullptr) {
    type = "std::logic_error";
  } else if (dynamic_cast<const std::system_error *>(&error) != nullptr) {
    type = "std::system_error";
  } else if (dynamic_cast<const std::runtime_error *>(&error) != nullptr) {
    type = "std::runtime_error";
  }
  return {
      {"type", type},
      {"code", "runtime.failure"},
      {"category", "runtime"},
      {"summary", single_line(error.what())},
      {"detail", bounded_text(error.what())},
      {"context", nlohmann::json::object()},
      {"source", "native"},
      {"retrySafe", false},
      {"remediation", ""},
      {"sanitized", true},
  };
}

void append_exception_chain(nlohmann::json &chain, const std::exception &error,
                            std::size_t depth) {
  if (depth >= kMaxExceptionChain) {
    return;
  }
  chain.push_back(exception_record(error));
  const auto *nested = dynamic_cast<const std::nested_exception *>(&error);
  if (nested == nullptr || nested->nested_ptr() == nullptr) {
    return;
  }
  try {
    nested->rethrow_nested();
  } catch (const std::exception &cause) {
    append_exception_chain(chain, cause, depth + 1);
  } catch (...) {
    if (chain.size() < kMaxExceptionChain) {
      chain.push_back({{"type", "unknown"},
                       {"code", "runtime.failure"},
                       {"category", "runtime"},
                       {"summary", "non-standard nested exception"},
                       {"detail", ""},
                       {"context", nlohmann::json::object()},
                       {"source", "native"},
                       {"retrySafe", false},
                       {"remediation", ""},
                       {"sanitized", true}});
    }
  }
}

nlohmann::json safe_events(const std::vector<nlohmann::json> &events) {
  nlohmann::json output = nlohmann::json::array();
  const std::size_t first =
      events.size() > kMaxRecentEvents ? events.size() - kMaxRecentEvents : 0;
  for (std::size_t index = first; index < events.size(); ++index) {
    const nlohmann::json &event = events[index];
    auto field = [&event](std::string_view name,
                          std::string_view fallback) -> std::string {
      if (!event.is_object()) {
        return name == "summary" ? event.dump() : std::string(fallback);
      }
      const auto found = event.find(std::string(name));
      return found != event.end() && found->is_string()
                 ? found->get<std::string>()
                 : std::string(fallback);
    };
    output.push_back({{"type", single_line(field("type", "event"), 256)},
                      {"summary", single_line(field("summary", ""))},
                      {"timestamp",
                       single_line(field("timestamp", ""), 128)}});
  }
  return output;
}

void secure_directory(const std::filesystem::path &directory) {
  std::error_code status_error;
  const auto before = std::filesystem::symlink_status(directory, status_error);
  if (!status_error && std::filesystem::is_symlink(before)) {
    throw std::filesystem::filesystem_error(
        "crash-report directory must not be a symlink", directory,
        std::make_error_code(std::errc::too_many_symbolic_link_levels));
  }
  std::filesystem::create_directories(directory);
  const auto after = std::filesystem::symlink_status(directory);
  if (std::filesystem::is_symlink(after) ||
      !std::filesystem::is_directory(after)) {
    throw std::filesystem::filesystem_error(
        "crash-report directory must be a real directory", directory,
        std::make_error_code(std::errc::not_a_directory));
  }
#if !defined(_WIN32)
  if (::chmod(directory.c_str(), static_cast<mode_t>(0700)) != 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot secure crash-report directory");
  }
#endif
}

void atomic_write(const std::filesystem::path &target,
                  std::string_view payload) {
  secure_directory(target.parent_path());
  static std::atomic<std::uint64_t> counter{0};
#if defined(_WIN32)
  const std::uint64_t process_id = GetCurrentProcessId();
#else
  const std::uint64_t process_id = static_cast<std::uint64_t>(::getpid());
#endif
  const auto unique_tick =
      std::chrono::steady_clock::now().time_since_epoch().count();
  const std::filesystem::path temporary =
      target.parent_path() /
      ("." + target.filename().string() + ".tmp-" +
       std::to_string(process_id) + "-" + std::to_string(unique_tick) + "-" +
       std::to_string(++counter));
#if defined(_WIN32)
  HANDLE handle = CreateFileW(temporary.c_str(), GENERIC_WRITE, 0, nullptr,
                              CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
  if (handle == INVALID_HANDLE_VALUE) {
    throw std::system_error(static_cast<int>(GetLastError()),
                            std::system_category(),
                            "cannot create crash-report temporary file");
  }
  try {
    std::size_t offset = 0;
    while (offset < payload.size()) {
      const DWORD chunk = static_cast<DWORD>(std::min<std::size_t>(
          payload.size() - offset, std::numeric_limits<DWORD>::max()));
      DWORD written = 0;
      if (!WriteFile(handle, payload.data() + offset, chunk, &written,
                     nullptr) ||
          written == 0) {
        throw std::system_error(static_cast<int>(GetLastError()),
                                std::system_category(),
                                "cannot write crash-report temporary file");
      }
      offset += written;
    }
    if (!FlushFileBuffers(handle)) {
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot sync crash-report temporary file");
    }
    if (!CloseHandle(handle)) {
      handle = INVALID_HANDLE_VALUE;
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot close crash-report temporary file");
    }
    handle = INVALID_HANDLE_VALUE;
  } catch (...) {
    if (handle != INVALID_HANDLE_VALUE) {
      (void)CloseHandle(handle);
    }
    (void)DeleteFileW(temporary.c_str());
    throw;
  }
#else
  const int descriptor = ::open(temporary.c_str(),
                                O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC,
                                static_cast<mode_t>(0600));
  if (descriptor < 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot create crash-report temporary file");
  }
  std::size_t offset = 0;
  while (offset < payload.size()) {
    const ssize_t count =
        ::write(descriptor, payload.data() + offset, payload.size() - offset);
    if (count < 0 && errno == EINTR) {
      continue;
    }
    if (count <= 0) {
      const int saved = count < 0 ? errno : EIO;
      (void)::close(descriptor);
      std::filesystem::remove(temporary);
      throw std::system_error(saved, std::generic_category(),
                              "cannot write crash-report temporary file");
    }
    offset += static_cast<std::size_t>(count);
  }
  const int sync_result = ::fsync(descriptor);
  const int sync_error = errno;
  const int close_result = ::close(descriptor);
  if (sync_result != 0 || close_result != 0) {
    const int saved = sync_result != 0 ? sync_error : errno;
    std::filesystem::remove(temporary);
    throw std::system_error(saved, std::generic_category(),
                            "cannot sync crash-report temporary file");
  }
#endif
#if defined(_WIN32)
  if (!MoveFileExW(temporary.c_str(), target.c_str(),
                   MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
    const int saved = static_cast<int>(GetLastError());
    (void)DeleteFileW(temporary.c_str());
    throw std::system_error(saved, std::system_category(),
                            "cannot replace crash report");
  }
#else
  try {
    std::filesystem::rename(temporary, target);
  } catch (...) {
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
    throw;
  }
  (void)::chmod(target.c_str(), static_cast<mode_t>(0600));
  int flags = O_RDONLY | O_CLOEXEC;
#if defined(O_DIRECTORY)
  flags |= O_DIRECTORY;
#endif
  const int directory_fd = ::open(target.parent_path().c_str(), flags);
  if (directory_fd >= 0) {
    (void)::fsync(directory_fd);
    (void)::close(directory_fd);
  }
#endif
}

std::string read_bounded(const std::filesystem::path &path,
                         std::size_t maximum) {
  const std::uintmax_t size = std::filesystem::file_size(path);
  if (size > maximum) {
    throw std::runtime_error("crash report exceeds the configured size ceiling");
  }
  std::ifstream input(path, std::ios::binary);
  if (!input) {
    throw std::runtime_error("cannot open crash report");
  }
  return {std::istreambuf_iterator<char>(input),
          std::istreambuf_iterator<char>()};
}

} // namespace

std::filesystem::path resolve_crash_report_path(
    std::string_view app, std::optional<std::filesystem::path> state_path) {
  const SnapshotPaths paths = resolve_snapshot_paths(app, std::move(state_path));
  return paths.directory / (std::string(app) + ".crash.json");
}

nlohmann::json build_crash_report(const CrashReportContext &context,
                                  const std::exception &error) {
  nlohmann::json chain = nlohmann::json::array();
  append_exception_chain(chain, error, 0);
  nlohmann::json platform = nlohmann::json::object();
  if (context.platform.empty()) {
    platform["system"] = native_system();
    platform["release"] = "unknown";
    platform["machine"] = "unknown";
  } else {
    for (const auto &[key, value] : context.platform) {
      platform[key] = value;
    }
  }
  const char *term = std::getenv("TERM");
  nlohmann::json report = {
      {"schema", kCrashReportSchema},
      {"createdAt", context.created_at.value_or(utc_now())},
      {"application",
       {{"id", context.application_id},
        {"version", context.application_version}}},
      {"framework", {{"name", "avui"}, {"version", "0.0.0"}}},
      {"platform", std::move(platform)},
      {"terminal",
       {{"profile", context.terminal_profile},
        {"term", term == nullptr || *term == '\0' ? "unknown" : term}}},
      {"lifecycleState", context.lifecycle_state},
      {"recentEvents", safe_events(context.recent_events)},
      {"exceptionChain", std::move(chain)},
      {"retention",
       {{"eventLimit", kMaxRecentEvents},
        {"exceptionLimit", kMaxExceptionChain},
        {"payloadPolicy", "metadata-only"}}},
  };
  sanitize_json_strings(report);
  data::Redactor(context.redaction_policy).redact(report);
  return report;
}

std::filesystem::path write_crash_report(const std::filesystem::path &path,
                                         const nlohmann::json &report,
                                         std::size_t max_size_bytes) {
  const std::string payload = report.dump() + '\n';
  if (payload.size() > max_size_bytes) {
    throw std::runtime_error("crash report exceeds the configured size ceiling");
  }
  const std::filesystem::path selected = std::filesystem::absolute(path);
  atomic_write(selected, payload);
  return selected;
}

nlohmann::json load_crash_report(const std::filesystem::path &path,
                                 std::size_t max_size_bytes) {
  nlohmann::json value = nlohmann::json::parse(read_bounded(path, max_size_bytes));
  if (!value.is_object() || value.value("schema", "") != kCrashReportSchema) {
    throw std::runtime_error("unsupported crash report schema");
  }
  sanitize_json_strings(value);
  data::Redactor{}.redact(value);
  return value;
}

CrashReportSummary summarize_crash_report(const std::filesystem::path &path,
                                          const nlohmann::json &report) {
  CrashReportSummary summary;
  summary.path = path;
  summary.created_at = single_line(report.value("createdAt", "unknown"), 128);
  const auto chain = report.find("exceptionChain");
  if (chain == report.end() || !chain->is_array() || chain->empty() ||
      !chain->front().is_object()) {
    summary.type = "unknown";
    summary.summary = "no summary";
    return summary;
  }
  summary.type = single_line(chain->front().value("type", "unknown"), 256);
  summary.summary = single_line(chain->front().value("summary", "no summary"));
  return summary;
}

std::filesystem::path write_diagnostics_export(
    const std::filesystem::path &path, const nlohmann::json &application,
    const nlohmann::json &configuration,
    const std::optional<nlohmann::json> &crash_report) {
  nlohmann::json document = {
      {"schema", kDiagnosticsExportSchema},
      {"application", application},
      {"configuration", configuration},
      {"crashReport", crash_report.value_or(nullptr)},
      {"runtimeServices", "disabled"},
      {"terminal", "not-acquired"},
  };
  sanitize_json_strings(document);
  data::Redactor{}.redact(document);
  const std::string payload = document.dump(2) + '\n';
  if (payload.size() > kDefaultMaxCrashReportBytes) {
    throw std::runtime_error(
        "diagnostics export exceeds the configured size ceiling");
  }
  const std::filesystem::path selected = std::filesystem::absolute(path);
  atomic_write(selected, payload);
  return selected;
}

std::string render_crash_chain(const nlohmann::json &report,
                               const data::TransformRegistry &registry) {
  if (!report.is_object()) {
    throw std::invalid_argument(
        "crash chain rendering requires a crash report object");
  }
  nlohmann::json chain = nlohmann::json::array();
  if (report.contains("exceptionChain")) {
    const nlohmann::json &found = report.at("exceptionChain");
    if (found.is_array()) {
      chain = found;
    }
  }
  const data::TransformResult result =
      registry.apply(kCrashTracebackTransform, chain);
  if (!result.ok) {
    throw std::runtime_error("crash traceback rendering failed: " +
                            result.error);
  }
  if (!result.value.is_string()) {
    throw std::runtime_error(
        "crash traceback transform must render text");
  }
  return result.value.get<std::string>();
}

std::string render_crash_chain(const nlohmann::json &report) {
  return render_crash_chain(report,
                           *data::TransformRegistry::with_builtins());
}

std::filesystem::path write_crash_text_export(
    const std::filesystem::path &path, const nlohmann::json &report,
    const data::TransformRegistry &registry, ExportFormat format,
    std::size_t max_size_bytes) {
  if (format != ExportFormat::Text && format != ExportFormat::Markdown) {
    throw std::invalid_argument(
        "crash text export supports only text and markdown formats");
  }
  const std::string payload = render_crash_chain(report, registry);
  if (payload.size() > max_size_bytes) {
    throw std::runtime_error(
        "crash text export exceeds the configured size ceiling");
  }
  const std::filesystem::path selected = std::filesystem::absolute(path);
  atomic_write(selected, payload);
  return selected;
}

std::filesystem::path write_crash_text_export(
    const std::filesystem::path &path, const nlohmann::json &report,
    ExportFormat format, std::size_t max_size_bytes) {
  return write_crash_text_export(
      path, report, *data::TransformRegistry::with_builtins(), format,
      max_size_bytes);
}

} // namespace avui::persistence
