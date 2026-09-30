#include <avui/persistence/export.hpp>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cmath>
#include <limits>
#include <map>
#include <mutex>
#include <set>
#include <stdexcept>
#include <system_error>
#include <utility>
#include <vector>

#include <avui/runtime/executor.hpp>
#include <avui/text/utf8.hpp>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <avui/portable/windows.hpp>
#else
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace avui::persistence {
namespace {

class ExportCancelled final : public std::runtime_error {
public:
  using std::runtime_error::runtime_error;
};

bool valid_format(ExportFormat value) noexcept {
  return value == ExportFormat::Csv || value == ExportFormat::Tsv ||
         value == ExportFormat::Json || value == ExportFormat::Jsonl ||
         value == ExportFormat::Markdown || value == ExportFormat::Text;
}

bool valid_scope(ExportScope value) noexcept {
  return value == ExportScope::WhatISee || value == ExportScope::All;
}

void require_correlation(std::string_view value) {
  if (value.empty() || value.size() > 256 ||
      value.find('\0') != std::string_view::npos ||
      !text::is_valid_utf8(value)) {
    throw std::invalid_argument("export correlation id must be bounded text");
  }
}

#if !defined(_WIN32)
int close_on_exec_flag() noexcept {
#if defined(O_CLOEXEC)
  return O_CLOEXEC;
#else
  return 0;
#endif
}

void sync_directory(const std::filesystem::path &directory) {
  int flags = O_RDONLY | close_on_exec_flag();
#if defined(O_DIRECTORY)
  flags |= O_DIRECTORY;
#endif
  const int descriptor = ::open(directory.c_str(), flags);
  if (descriptor < 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot open export directory for sync");
  }
  if (::fsync(descriptor) != 0) {
    const int saved_errno = errno;
    (void)::close(descriptor);
    throw std::system_error(saved_errno, std::generic_category(),
                            "cannot sync export directory");
  }
  if (::close(descriptor) != 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot close export directory");
  }
}
#else
void sync_directory(const std::filesystem::path &) {}
#endif

class AtomicExportWriter final {
public:
  AtomicExportWriter(const std::filesystem::path &target, bool force,
                     std::shared_ptr<std::atomic_bool> cancelled)
      : target_(target), force_(force), cancelled_(std::move(cancelled)) {
    if (!std::filesystem::is_directory(target_.parent_path())) {
      throw std::filesystem::filesystem_error(
          "export parent directory is absent", target_.parent_path(),
          std::make_error_code(std::errc::no_such_file_or_directory));
    }
#if defined(_WIN32)
    static std::atomic<std::uint64_t> counter{0};
    for (std::size_t attempt = 0; attempt < 128; ++attempt) {
      temporary_ = target_.parent_path() /
                   (L"." + target_.filename().wstring() + L".tmp-" +
                    std::to_wstring(GetCurrentProcessId()) + L"-" +
                    std::to_wstring(++counter));
      handle_ = CreateFileW(temporary_.c_str(), GENERIC_WRITE, FILE_SHARE_READ,
                            nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL,
                            nullptr);
      if (handle_ != INVALID_HANDLE_VALUE) {
        return;
      }
      if (GetLastError() != ERROR_FILE_EXISTS) {
        throw std::system_error(static_cast<int>(GetLastError()),
                                std::system_category(),
                                "cannot create export temporary file");
      }
    }
    throw std::runtime_error("cannot allocate export temporary file");
#else
    std::string pattern =
        (target_.parent_path() /
         ("." + target_.filename().string() + ".tmp-XXXXXX"))
            .string();
    std::vector<char> writable(pattern.begin(), pattern.end());
    writable.push_back('\0');
    descriptor_ = ::mkstemp(writable.data());
    if (descriptor_ < 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot create export temporary file");
    }
    temporary_ = std::filesystem::path(writable.data());
    if (::fchmod(descriptor_, static_cast<mode_t>(0600)) != 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot secure export temporary file");
    }
#endif
  }

  ~AtomicExportWriter() {
#if defined(_WIN32)
    if (handle_ != INVALID_HANDLE_VALUE) {
      (void)CloseHandle(handle_);
    }
#else
    if (descriptor_ >= 0) {
      (void)::close(descriptor_);
    }
#endif
    std::error_code ignored;
    std::filesystem::remove(temporary_, ignored);
  }

  void write(std::string_view payload) {
    check_cancelled();
    std::size_t offset = 0;
    while (offset < payload.size()) {
      check_cancelled();
      const std::size_t remaining = payload.size() - offset;
#if defined(_WIN32)
      const DWORD chunk = static_cast<DWORD>(
          std::min<std::size_t>(remaining, std::numeric_limits<DWORD>::max()));
      DWORD written = 0;
      if (!WriteFile(handle_, payload.data() + offset, chunk, &written,
                     nullptr) || written == 0) {
        throw std::system_error(static_cast<int>(GetLastError()),
                                std::system_category(),
                                "cannot write export temporary file");
      }
      offset += written;
#else
      const ssize_t count =
          ::write(descriptor_, payload.data() + offset, remaining);
      if (count < 0 && errno == EINTR) {
        continue;
      }
      if (count <= 0) {
        throw std::system_error(count < 0 ? errno : EIO,
                                std::generic_category(),
                                "cannot write export temporary file");
      }
      offset += static_cast<std::size_t>(count);
#endif
    }
    size_ += payload.size();
  }

  void commit() {
    check_cancelled();
#if defined(_WIN32)
    if (!FlushFileBuffers(handle_)) {
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot sync export temporary file");
    }
    if (!CloseHandle(handle_)) {
      handle_ = INVALID_HANDLE_VALUE;
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot close export temporary file");
    }
    handle_ = INVALID_HANDLE_VALUE;
    const DWORD flags = MOVEFILE_WRITE_THROUGH |
                        (force_ ? MOVEFILE_REPLACE_EXISTING : 0);
    if (!MoveFileExW(temporary_.c_str(), target_.c_str(), flags)) {
      const DWORD failure = GetLastError();
      if (!force_ && (failure == ERROR_ALREADY_EXISTS ||
                      failure == ERROR_FILE_EXISTS)) {
        throw std::system_error(
            std::make_error_code(std::errc::file_exists),
            "export destination already exists");
      }
      throw std::system_error(static_cast<int>(failure),
                              std::system_category(),
                              "cannot commit export destination");
    }
#else
    if (::fsync(descriptor_) != 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot sync export temporary file");
    }
    if (::close(descriptor_) != 0) {
      descriptor_ = -1;
      throw std::system_error(errno, std::generic_category(),
                              "cannot close export temporary file");
    }
    descriptor_ = -1;
    sync_directory(target_.parent_path());
    if (force_) {
      if (::rename(temporary_.c_str(), target_.c_str()) != 0) {
        throw std::system_error(errno, std::generic_category(),
                                "cannot commit export destination");
      }
    } else {
      if (::link(temporary_.c_str(), target_.c_str()) != 0) {
        throw std::system_error(errno, std::generic_category(),
                                errno == EEXIST
                                    ? "export destination already exists"
                                    : "cannot commit export destination");
      }
      if (::unlink(temporary_.c_str()) != 0) {
        throw std::system_error(errno, std::generic_category(),
                                "cannot remove export temporary link");
      }
    }
    sync_directory(target_.parent_path());
#endif
    temporary_.clear();
  }

  std::uint64_t size() const noexcept { return size_; }

private:
  void check_cancelled() const {
    if (cancelled_->load()) {
      throw ExportCancelled("export was cancelled");
    }
  }

  std::filesystem::path target_;
  std::filesystem::path temporary_;
  bool force_ = false;
  std::shared_ptr<std::atomic_bool> cancelled_;
  std::uint64_t size_ = 0;
#if defined(_WIN32)
  HANDLE handle_ = INVALID_HANDLE_VALUE;
#else
  int descriptor_ = -1;
#endif
};

nlohmann::json redact_value(const nlohmann::json &value,
                            const data::Redactor &redactor,
                            ExportRedactionSummary &summary) {
  if (value.is_object()) {
    nlohmann::json output = nlohmann::json::object();
    for (const auto &[key, selected] : value.items()) {
      nlohmann::json redacted_key = key;
      redactor.redact_explicit_values(redacted_key);
      if (redactor.key_is_sensitive(key) || redacted_key != key) {
        ++summary.fields_excluded;
        continue;
      }
      output[key] = redact_value(selected, redactor, summary);
    }
    return output;
  }
  if (value.is_array()) {
    nlohmann::json output = nlohmann::json::array();
    for (const auto &selected : value) {
      output.push_back(redact_value(selected, redactor, summary));
    }
    return output;
  }
  nlohmann::json output = value;
  redactor.redact_explicit_values(output);
  if (output != value) {
    ++summary.values_redacted;
  }
  return output;
}

std::vector<std::string> selected_columns(const ExportDataset &dataset,
                                          const data::Redactor &redactor,
                                          ExportRedactionSummary &summary) {
  std::set<std::string> derived;
  if (dataset.columns.empty()) {
    for (const auto &record : dataset.records) {
      if (record.is_object()) {
        for (const auto &[key, value] : record.items()) {
          (void)value;
          derived.insert(key);
        }
      }
    }
  }
  const std::vector<std::string> columns =
      dataset.columns.empty()
          ? (derived.empty() ? std::vector<std::string>{"value"}
                             : std::vector<std::string>{derived.begin(),
                                                        derived.end()})
          : dataset.columns;
  std::vector<std::string> output;
  for (const std::string &column : columns) {
    nlohmann::json redacted = column;
    redactor.redact_explicit_values(redacted);
    if (redactor.key_is_sensitive(column) || redacted != column) {
      ++summary.fields_excluded;
    } else {
      output.push_back(column);
    }
  }
  return output;
}

std::string cell_text(const nlohmann::json &value) {
  if (value.is_null()) {
    return {};
  }
  if (value.is_string()) {
    return value.get<std::string>();
  }
  return value.dump();
}

std::vector<std::string> record_cells(const nlohmann::json &record,
                                      const std::vector<std::string> &columns) {
  std::vector<std::string> output;
  output.reserve(columns.size());
  if (!record.is_object()) {
    output.push_back(cell_text(record));
    output.resize(columns.size());
    return output;
  }
  for (const std::string &column : columns) {
    const auto found = record.find(column);
    output.push_back(found == record.end() ? std::string()
                                           : cell_text(*found));
  }
  return output;
}

std::string formula_safe(std::string value) {
  const auto found = std::find_if_not(value.begin(), value.end(), [](char c) {
    return c == ' ' || c == '\t' || c == '\r' || c == '\n';
  });
  if (found != value.end() &&
      (*found == '=' || *found == '+' || *found == '-' || *found == '@')) {
    value.insert(value.begin(), '\'');
  }
  return value;
}

std::string delimited_cell(std::string value, char delimiter) {
  value = formula_safe(std::move(value));
  if (value.find(delimiter) == std::string::npos &&
      value.find('"') == std::string::npos &&
      value.find('\r') == std::string::npos &&
      value.find('\n') == std::string::npos) {
    return value;
  }
  std::string output = "\"";
  for (const char character : value) {
    if (character == '"') {
      output += "\"\"";
    } else {
      output += character;
    }
  }
  output += '"';
  return output;
}

std::string markdown_cell(std::string_view value) {
  std::string output;
  for (std::size_t index = 0; index < value.size(); ++index) {
    const char character = value[index];
    if (character == '\\') {
      output += "\\\\";
    } else if (character == '|') {
      output += "\\|";
    } else if (character == '\r' || character == '\n') {
      output += "<br>";
      if (character == '\r' && index + 1 < value.size() &&
          value[index + 1] == '\n') {
        ++index;
      }
    } else {
      output += character;
    }
  }
  return output;
}

std::string join_delimited(const std::vector<std::string> &values,
                           char delimiter) {
  std::string output;
  for (std::size_t index = 0; index < values.size(); ++index) {
    if (index != 0) {
      output += delimiter;
    }
    output += delimited_cell(values[index], delimiter);
  }
  return output;
}

std::string join_markdown(const std::vector<std::string> &values) {
  std::string output = "| ";
  for (std::size_t index = 0; index < values.size(); ++index) {
    if (index != 0) {
      output += " | ";
    }
    output += markdown_cell(values[index]);
  }
  output += " |\n";
  return output;
}

ExportResult write_export(const ExportRequest &request,
                          const ExportDataset &dataset,
                          const data::RedactionPolicy &policy,
                          const std::shared_ptr<std::atomic_bool> &cancelled) {
  const data::Redactor redactor(policy);
  ExportRedactionSummary summary;
  const std::vector<std::string> columns =
      selected_columns(dataset, redactor, summary);
  const auto selected_record = [&](const nlohmann::json &record) {
    if (cancelled->load()) {
      throw ExportCancelled("export was cancelled");
    }
    nlohmann::json selected = redact_value(record, redactor, summary);
    if (selected.is_object()) {
      nlohmann::json projected = nlohmann::json::object();
      for (const std::string &column : columns) {
        const auto found = selected.find(column);
        if (found != selected.end()) {
          projected[column] = *found;
        }
      }
      selected = std::move(projected);
    }
    return selected;
  };

  AtomicExportWriter writer(request.destination, request.force, cancelled);
  if (request.format == ExportFormat::Csv ||
      request.format == ExportFormat::Tsv) {
    const char delimiter = request.format == ExportFormat::Csv ? ',' : '\t';
    writer.write(join_delimited(columns, delimiter) + "\r\n");
    for (const auto &source : dataset.records) {
      const nlohmann::json record = selected_record(source);
      writer.write(join_delimited(record_cells(record, columns), delimiter) +
                   "\r\n");
    }
  } else if (request.format == ExportFormat::Json) {
    writer.write("[");
    std::size_t index = 0;
    for (const auto &source : dataset.records) {
      const nlohmann::json record = selected_record(source);
      if (index++ != 0) {
        writer.write(",");
      }
      writer.write(record.dump());
    }
    writer.write("]\n");
  } else if (request.format == ExportFormat::Jsonl) {
    for (const auto &source : dataset.records) {
      const nlohmann::json record = selected_record(source);
      writer.write(record.dump() + "\n");
    }
  } else if (request.format == ExportFormat::Markdown) {
    writer.write(join_markdown(columns));
    writer.write(join_markdown(
        std::vector<std::string>(columns.size(), "---")));
    for (const auto &source : dataset.records) {
      const nlohmann::json record = selected_record(source);
      writer.write(join_markdown(record_cells(record, columns)));
    }
  } else {
    for (std::size_t index = 0; index < columns.size(); ++index) {
      if (index != 0) {
        writer.write("\t");
      }
      writer.write(columns[index]);
    }
    writer.write("\n");
    for (const auto &source : dataset.records) {
      const nlohmann::json record = selected_record(source);
      const std::vector<std::string> cells = record_cells(record, columns);
      for (std::size_t index = 0; index < cells.size(); ++index) {
        if (index != 0) {
          writer.write("\t");
        }
        std::string cell = cells[index];
        std::replace(cell.begin(), cell.end(), '\r', ' ');
        std::replace(cell.begin(), cell.end(), '\n', ' ');
        writer.write(cell);
      }
      writer.write("\n");
    }
  }
  writer.commit();
  return ExportResult{request.format, writer.size(), dataset.records.size(),
                      summary};
}

std::string safe_diagnostic(const std::exception &error) {
  std::string output = error.what();
  std::replace(output.begin(), output.end(), '\0', ' ');
  std::replace(output.begin(), output.end(), '\r', ' ');
  std::replace(output.begin(), output.end(), '\n', ' ');
  if (output.empty()) {
    output = "export failed";
  }
  if (output.size() > 1024) {
    output.resize(1024);
  }
  return output;
}

} // namespace

const char *to_string(ExportFormat value) noexcept {
  switch (value) {
  case ExportFormat::Csv:
    return "csv";
  case ExportFormat::Tsv:
    return "tsv";
  case ExportFormat::Json:
    return "json";
  case ExportFormat::Jsonl:
    return "jsonl";
  case ExportFormat::Markdown:
    return "markdown";
  case ExportFormat::Text:
    return "text";
  }
  return "json";
}

const char *to_string(ExportScope value) noexcept {
  return value == ExportScope::WhatISee ? "export-what-I-see" : "export-all";
}

bool export_format_from_string(std::string_view value,
                               ExportFormat &output) noexcept {
  static const std::map<std::string_view, ExportFormat> values = {
      {"csv", ExportFormat::Csv},       {"tsv", ExportFormat::Tsv},
      {"json", ExportFormat::Json},     {"jsonl", ExportFormat::Jsonl},
      {"markdown", ExportFormat::Markdown}, {"text", ExportFormat::Text},
  };
  const auto found = values.find(value);
  if (found == values.end()) {
    return false;
  }
  output = found->second;
  return true;
}

bool export_scope_from_string(std::string_view value,
                              ExportScope &output) noexcept {
  if (value == "export-what-I-see") {
    output = ExportScope::WhatISee;
    return true;
  }
  if (value == "export-all") {
    output = ExportScope::All;
    return true;
  }
  return false;
}

void ExportRequest::validate() {
  if (!valid_format(format) || !valid_scope(scope)) {
    throw std::invalid_argument("export format or scope is invalid");
  }
  const std::string spelling = destination.string();
  if (spelling.empty() || spelling.size() > 4096 ||
      spelling.find('\0') != std::string::npos || destination.filename().empty() ||
      destination.filename() == "." || destination.filename() == "..") {
    throw std::invalid_argument(
        "export destination must name a bounded file path");
  }
  destination = std::filesystem::absolute(destination).lexically_normal();
  if (presentation &&
      (presentation->empty() || presentation->size() > 4096 ||
       presentation->find('\0') != std::string::npos ||
       !text::is_valid_utf8(*presentation))) {
    throw std::invalid_argument(
        "export presentation must be a bounded address");
  }
}

void ExportDataset::validate() const {
  if (!records.is_array()) {
    throw std::invalid_argument("export records must be an array");
  }
  std::set<std::string> names;
  for (const std::string &column : columns) {
    if (column.empty() || column.size() > 1024 ||
        column.find('\0') != std::string::npos ||
        !text::is_valid_utf8(column) || !names.insert(column).second) {
      throw std::invalid_argument(
          "export columns must be unique bounded names");
    }
  }
}

nlohmann::json ExportRedactionSummary::to_json() const {
  return {{"fieldsExcluded", fields_excluded},
          {"valuesRedacted", values_redacted}};
}

nlohmann::json ExportResult::to_json() const {
  return {{"format", to_string(format)},
          {"sizeBytes", size_bytes},
          {"rowCount", row_count},
          {"redaction", redaction.to_json()}};
}

void ExportOperationResult::validate() const {
  if (status != "completed" && status != "failed" && status != "cancelled") {
    throw std::invalid_argument("export operation status is invalid");
  }
  require_correlation(correlation_id);
  if (status == "completed") {
    if (!result || diagnostic) {
      throw std::invalid_argument(
          "completed export requires only an export result");
    }
    return;
  }
  if (result || !diagnostic || diagnostic->empty() || diagnostic->size() > 1024 ||
      diagnostic->find('\0') != std::string::npos ||
      !text::is_valid_utf8(*diagnostic)) {
    throw std::invalid_argument(
        "failed export requires only a bounded diagnostic");
  }
}

void ExportStart::validate() const {
  require_correlation(correlation_id);
  if (terminal) {
    terminal->validate();
    if (terminal->correlation_id != correlation_id) {
      throw std::invalid_argument(
          "export start terminal correlation does not match");
    }
  }
}

struct ExportService::SharedState {
  std::mutex mutex;
  std::map<std::string, std::shared_ptr<std::atomic_bool>> active;
  data::RedactionPolicy redaction;
  bool closed = false;
};

ExportService::ExportService(std::shared_ptr<ThreadExecutor> executor,
                             data::RedactionPolicy redaction)
    : state_(std::make_shared<SharedState>()), executor_(std::move(executor)) {
  state_->redaction = std::move(redaction);
  if (!executor_) {
    executor_ = std::make_shared<ThreadExecutor>(1, 32);
    owns_executor_ = true;
  }
}

ExportService::~ExportService() {
  close();
  if (owns_executor_) {
    executor_->shutdown();
  }
}

ExportStart ExportService::start(ExportRequest request, ExportDataset dataset,
                                 std::string correlation_id,
                                 Completion completion) {
  request.validate();
  dataset.validate();
  require_correlation(correlation_id);
  if (!completion) {
    throw std::invalid_argument("export completion must be callable");
  }
  const auto cancelled = std::make_shared<std::atomic_bool>(false);
  {
    std::lock_guard<std::mutex> lock(state_->mutex);
    if (state_->closed) {
      ExportStart result{
          correlation_id,
          ExportOperationResult{"failed", correlation_id, std::nullopt,
                                "export service is closed"}};
      result.validate();
      return result;
    }
    if (!state_->active.emplace(correlation_id, cancelled).second) {
      throw std::invalid_argument("export correlation id is already active");
    }
  }
  const std::shared_ptr<SharedState> state = state_;
  const bool accepted = executor_->try_submit(
      [state, request = std::move(request), dataset = std::move(dataset),
       correlation_id, cancelled, completion = std::move(completion)]() mutable {
        ExportOperationResult terminal;
        terminal.correlation_id = correlation_id;
        try {
          terminal.status = "completed";
          terminal.result =
              write_export(request, dataset, state->redaction, cancelled);
        } catch (const ExportCancelled &error) {
          terminal.status = "cancelled";
          terminal.diagnostic = safe_diagnostic(error);
        } catch (const std::exception &error) {
          terminal.status = "failed";
          const std::error_code file_exists =
              std::make_error_code(std::errc::file_exists);
          const auto *system = dynamic_cast<const std::system_error *>(&error);
          terminal.diagnostic = system != nullptr && system->code() == file_exists
                                    ? "export destination already exists; set force to overwrite"
                                    : safe_diagnostic(error);
        }
        terminal.validate();
        {
          std::lock_guard<std::mutex> lock(state->mutex);
          if (state->active.erase(correlation_id) == 0) {
            return;
          }
        }
        completion(std::move(terminal));
      });
  if (!accepted) {
    {
      std::lock_guard<std::mutex> lock(state_->mutex);
      state_->active.erase(correlation_id);
    }
    ExportStart result{
        correlation_id,
        ExportOperationResult{"failed", correlation_id, std::nullopt,
                              "export worker queue is full"}};
    result.validate();
    return result;
  }
  ExportStart result{std::move(correlation_id), std::nullopt};
  result.validate();
  return result;
}

bool ExportService::cancel(std::string_view correlation_id, std::string) {
  std::lock_guard<std::mutex> lock(state_->mutex);
  const auto found = state_->active.find(std::string(correlation_id));
  if (found == state_->active.end()) {
    return false;
  }
  found->second->store(true);
  return true;
}

void ExportService::close() noexcept {
  std::lock_guard<std::mutex> lock(state_->mutex);
  if (state_->closed) {
    return;
  }
  state_->closed = true;
  for (const auto &[correlation, cancelled] : state_->active) {
    (void)correlation;
    cancelled->store(true);
  }
}

} // namespace avui::persistence
