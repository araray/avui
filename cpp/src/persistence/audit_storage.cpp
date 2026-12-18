#include <avui/persistence/audit_storage.hpp>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <optional>
#include <regex>
#include <set>
#include <sstream>
#include <system_error>
#include <utility>

#include <avui/persistence/snapshot.hpp>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <avui/portable/windows.hpp>
#else
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

namespace avui::persistence {
namespace {

constexpr std::size_t kMaximumJsonDepth = 64;
constexpr std::size_t kMaximumJsonNodes = 100'000;
const std::regex kSegmentName(R"(^seg_([0-9]{20})\.jsonl$)");

[[noreturn]] void fail(const std::string &message) {
  throw AuditStorageError("avui::persistence::audit: " + message);
}

bool valid_digest(std::string_view value) noexcept {
  if (value.size() != 71 || value.substr(0, 7) != "sha256:") {
    return false;
  }
  return std::all_of(value.begin() + 7, value.end(), [](const char value) {
    return (value >= '0' && value <= '9') || (value >= 'a' && value <= 'f');
  });
}

void exact_keys(const nlohmann::json &value,
                std::initializer_list<std::string_view> keys,
                std::string_view context) {
  if (!value.is_object() || value.size() != keys.size()) {
    fail(std::string(context) + " has an invalid object shape");
  }
  for (const std::string_view key : keys) {
    if (!value.contains(std::string(key))) {
      fail(std::string(context) + " has an invalid object shape");
    }
  }
}

std::uint64_t unsigned_value(const nlohmann::json &value,
                             std::string_view context,
                             std::uint64_t minimum = 0) {
  std::uint64_t output = 0;
  if (value.is_number_unsigned()) {
    output = value.get<std::uint64_t>();
  } else if (value.is_number_integer() && value.get<std::int64_t>() >= 0) {
    output = static_cast<std::uint64_t>(value.get<std::int64_t>());
  } else {
    fail(std::string(context) + " must be a bounded integer");
  }
  if (output < minimum) {
    fail(std::string(context) + " must be a bounded integer");
  }
  return output;
}

std::string text_value(const nlohmann::json &value,
                       std::string_view context) {
  if (!value.is_string() || value.get_ref<const std::string &>().empty() ||
      value.get_ref<const std::string &>().find('\0') != std::string::npos) {
    fail(std::string(context) + " must be bounded text");
  }
  return value.get<std::string>();
}

std::optional<std::string> digest_or_null(const nlohmann::json &value,
                                          std::string_view context) {
  if (value.is_null()) {
    return std::nullopt;
  }
  const std::string output = text_value(value, context);
  if (!valid_digest(output)) {
    fail(std::string(context) + " must be a SHA-256 digest or null");
  }
  return output;
}

class DuplicateKeySax final : public nlohmann::json_sax<nlohmann::json> {
public:
  bool null() override { return node(); }
  bool boolean(bool) override { return node(); }
  bool number_integer(number_integer_t) override { return node(); }
  bool number_unsigned(number_unsigned_t) override { return node(); }
  bool number_float(number_float_t value, const string_t &) override {
    return std::isfinite(value) && node();
  }
  bool string(string_t &) override { return node(); }
  bool binary(binary_t &) override { return false; }
  bool start_object(std::size_t) override {
    if (!node()) {
      return false;
    }
    keys_.emplace_back();
    ++depth_;
    return true;
  }
  bool key(string_t &value) override {
    if (keys_.empty() || !keys_.back().insert(value).second) {
      invalid_ = true;
      return false;
    }
    return true;
  }
  bool end_object() override {
    if (keys_.empty()) {
      return false;
    }
    --depth_;
    keys_.pop_back();
    return true;
  }
  bool start_array(std::size_t) override {
    if (!node()) {
      return false;
    }
    ++depth_;
    return true;
  }
  bool end_array() override {
    --depth_;
    return true;
  }
  bool parse_error(std::size_t, const std::string &,
                   const nlohmann::detail::exception &) override {
    invalid_ = true;
    return false;
  }
  bool invalid() const noexcept { return invalid_ || bounded_; }

private:
  bool node() {
    ++nodes_;
    if (depth_ > kMaximumJsonDepth || nodes_ > kMaximumJsonNodes) {
      bounded_ = true;
      return false;
    }
    return true;
  }

  std::vector<std::set<std::string>> keys_;
  std::size_t depth_ = 0;
  std::size_t nodes_ = 0;
  bool invalid_ = false;
  bool bounded_ = false;
};

nlohmann::json parse_line(std::string_view payload,
                          const std::filesystem::path &path,
                          std::size_t line) {
  DuplicateKeySax checker;
  const bool checked = nlohmann::json::sax_parse(
      payload.begin(), payload.end(), &checker,
      nlohmann::json::input_format_t::json, true, false);
  if (!checked || checker.invalid()) {
    fail(path.filename().string() + ":" + std::to_string(line) +
         ": invalid or duplicate-key audit JSON");
  }
  try {
    nlohmann::json value = nlohmann::json::parse(payload);
    if (!value.is_object()) {
      fail(path.filename().string() + ":" + std::to_string(line) +
           ": audit line must be an object");
    }
    return value;
  } catch (const nlohmann::json::exception &) {
    fail(path.filename().string() + ":" + std::to_string(line) +
         ": invalid audit JSON");
  }
}

void secure_directory(const std::filesystem::path &directory) {
  std::error_code error;
  const auto before = std::filesystem::symlink_status(directory, error);
  if (!error && std::filesystem::is_symlink(before)) {
    fail("audit directory must not be a symlink: " + directory.string());
  }
  std::filesystem::create_directories(directory);
  const auto after = std::filesystem::symlink_status(directory);
  if (std::filesystem::is_symlink(after) ||
      !std::filesystem::is_directory(after)) {
    fail("audit directory is not a safe directory: " + directory.string());
  }
#if !defined(_WIN32)
  if (::chmod(directory.c_str(), static_cast<mode_t>(0700)) != 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot secure audit directory");
  }
#endif
}

void secure_file(const std::filesystem::path &path) {
#if !defined(_WIN32)
  if (::chmod(path.c_str(), static_cast<mode_t>(0600)) != 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot secure audit file");
  }
#else
  (void)path;
#endif
}

void sync_file(const std::filesystem::path &path) {
#if defined(_WIN32)
  // The share mode must allow what OTHER holders are doing: the active
  // segment's writer (ofstream) holds GENERIC_WRITE, so this opener must
  // share read AND write. The access mask needs write too: Windows'
  // FlushFileBuffers requires it (POSIX fsync works on O_RDONLY).
  HANDLE handle = CreateFileW(path.c_str(), GENERIC_READ | GENERIC_WRITE,
                              FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                              OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
  if (handle == INVALID_HANDLE_VALUE) {
    throw std::system_error(static_cast<int>(GetLastError()),
                            std::system_category(), "cannot open audit file");
  }
  const bool flushed = FlushFileBuffers(handle) != 0;
  const DWORD saved_error = flushed ? ERROR_SUCCESS : GetLastError();
  (void)CloseHandle(handle);
  if (!flushed) {
    throw std::system_error(static_cast<int>(saved_error),
                            std::system_category(), "cannot sync audit file");
  }
#else
  const int descriptor = ::open(path.c_str(), O_RDONLY
#if defined(O_CLOEXEC)
                                             | O_CLOEXEC
#endif
  );
  if (descriptor < 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot open audit file for sync");
  }
  const int result = ::fsync(descriptor);
  const int saved_errno = errno;
  (void)::close(descriptor);
  if (result != 0) {
    throw std::system_error(saved_errno, std::generic_category(),
                            "cannot sync audit file");
  }
#endif
}

void sync_directory(const std::filesystem::path &directory) {
#if !defined(_WIN32)
  const int descriptor = ::open(directory.c_str(), O_RDONLY
#if defined(O_CLOEXEC)
                                                  | O_CLOEXEC
#endif
#if defined(O_DIRECTORY)
                                                  | O_DIRECTORY
#endif
  );
  if (descriptor < 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot open audit directory for sync");
  }
  const int result = ::fsync(descriptor);
  const int saved_errno = errno;
  (void)::close(descriptor);
  if (result != 0) {
    throw std::system_error(saved_errno, std::generic_category(),
                            "cannot sync audit directory");
  }
#else
  (void)directory;
#endif
}

std::string read_bounded(const std::filesystem::path &path,
                         std::size_t ceiling) {
  const std::uintmax_t size = std::filesystem::file_size(path);
  if (size > ceiling) {
    fail("audit segment is unreasonably large: " + path.string());
  }
  std::ifstream input(path, std::ios::binary);
  if (!input) {
    fail("cannot read audit segment: " + path.string());
  }
  std::string payload(static_cast<std::size_t>(size), '\0');
  input.read(payload.data(), static_cast<std::streamsize>(payload.size()));
  if (input.gcount() != static_cast<std::streamsize>(payload.size())) {
    fail("audit segment changed while being read: " + path.string());
  }
  return payload;
}

std::string segment_identifier(std::uint64_t number) {
  std::ostringstream output;
  output << "seg_" << std::setw(20) << std::setfill('0') << number;
  return output.str();
}

} // namespace

struct AuditSegmentStore::Impl final {
  struct StoredRecord {
    control::AuditRecord record;
    std::size_t bytes = 0;
    std::filesystem::path path;
  };

  explicit Impl(AuditStorageConfig selected)
      : config(std::move(selected)), directory(config.state_directory / "audit"),
        clock(config.clock ? std::move(config.clock)
                           : std::function<std::uint64_t()>([] {
                               using namespace std::chrono;
                               return static_cast<std::uint64_t>(
                                   duration_cast<milliseconds>(
                                       system_clock::now().time_since_epoch())
                                       .count());
                             })) {}

  ~Impl() { close(); }

  std::uint64_t now() const {
    try {
      return clock();
    } catch (const std::exception &error) {
      fail(std::string("audit clock failed: ") + error.what());
    }
  }

  void acquire_lock() {
    const std::filesystem::path path = directory / "audit.lock";
#if defined(_WIN32)
    // flock-equivalent: the handle itself is fully shared (readers of the
    // trail must never be blocked by the lock file); writer exclusivity is
    // the byte-range lock below, exactly like the POSIX advisory lock.
    lock_handle = CreateFileW(path.c_str(), GENERIC_READ | GENERIC_WRITE,
                              FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                              OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (lock_handle == INVALID_HANDLE_VALUE) {
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot acquire audit lock");
    }
    // flock-faithful: exclusive range far past the empty lock file, so
    // mutual exclusion works without ever blocking readers (POSIX flock
    // never blocks reads).
    OVERLAPPED overlapped{};
    overlapped.Offset = 0x7F000000;
    if (!LockFileEx(lock_handle, LOCKFILE_EXCLUSIVE_LOCK |
                                     LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0,
                    &overlapped)) {
      const DWORD error = GetLastError();
      (void)CloseHandle(lock_handle);
      lock_handle = INVALID_HANDLE_VALUE;
      if (error == ERROR_SHARING_VIOLATION || error == ERROR_LOCK_VIOLATION) {
        fail("audit trail is already owned by another process");
      }
      throw std::system_error(static_cast<int>(error), std::system_category(),
                              "cannot acquire audit lock");
    }
#else
    lock_descriptor = ::open(
        path.c_str(), O_RDWR | O_CREAT
#if defined(O_CLOEXEC)
                          | O_CLOEXEC
#endif
#if defined(O_NOFOLLOW)
                          | O_NOFOLLOW
#endif
        ,
        static_cast<mode_t>(0600));
    if (lock_descriptor < 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot open audit lock");
    }
    if (::flock(lock_descriptor, LOCK_EX | LOCK_NB) != 0) {
      const int saved_errno = errno;
      (void)::close(lock_descriptor);
      lock_descriptor = -1;
      if (saved_errno == EWOULDBLOCK || saved_errno == EAGAIN) {
        fail("audit trail is already owned by another process");
      }
      throw std::system_error(saved_errno, std::generic_category(),
                              "cannot acquire audit lock");
    }
    if (::fchmod(lock_descriptor, static_cast<mode_t>(0600)) != 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot secure audit lock");
    }
#endif
  }

  void recover() {
    std::vector<std::pair<std::uint64_t, std::filesystem::path>> paths;
    for (const auto &entry : std::filesystem::directory_iterator(directory)) {
      std::smatch match;
      const std::string filename = entry.path().filename().string();
      if (!std::regex_match(filename, match, kSegmentName)) {
        continue;
      }
      const auto status = std::filesystem::symlink_status(entry.path());
      if (std::filesystem::is_symlink(status) ||
          !std::filesystem::is_regular_file(status)) {
        fail("audit segment is unsafe: " + entry.path().string());
      }
      paths.emplace_back(std::stoull(match[1].str()), entry.path());
    }
    std::sort(paths.begin(), paths.end());
    for (std::size_t index = 0; index < paths.size(); ++index) {
      if (index > 0 && paths[index].first != paths[index - 1].first + 1) {
        fail("audit segment numbering is not contiguous");
      }
      recover_segment(paths[index].first, paths[index].second,
                      index + 1 == paths.size(), index == 0);
    }
    if (!paths.empty()) {
      next_segment = paths.back().first;
    }
    if (records.size() > config.max_records || retained_bytes > config.max_bytes) {
      if (records.empty() || records.back().record.event != "replay.marker") {
        fail("audit retention bounds were exceeded without a marker");
      }
      retire_oldest_segments();
    }
  }

  void recover_segment(std::uint64_t number,
                       const std::filesystem::path &path, bool last,
                       bool first) {
    secure_file(path);
    const std::string payload =
        read_bounded(path, config.max_bytes + config.max_segment_bytes);
    if (payload.empty()) {
      fail("audit segment is empty: " + path.string());
    }
    if (payload.back() != '\n') {
      fail("audit segment has a partial final line: " + path.string());
    }
    std::vector<std::string_view> lines;
    std::size_t start = 0;
    while (start < payload.size()) {
      const std::size_t end = payload.find('\n', start);
      lines.emplace_back(payload.data() + start, end - start);
      start = end + 1;
    }
    const nlohmann::json header = parse_line(lines.front(), path, 1);
    exact_keys(header, {"segment"}, "audit header");
    const nlohmann::json &segment = header.at("segment");
    exact_keys(segment,
               {"schema", "segmentId", "app", "opened_ms", "closed_ms",
                "prevSegmentDigest"},
               "audit segment header");
    const std::string expected_id = segment_identifier(number);
    const std::string selected_id =
        text_value(segment.at("segmentId"), "audit segment id");
    const std::optional<std::string> selected_previous =
        digest_or_null(segment.at("prevSegmentDigest"),
                       "audit previous segment digest");
    if (first && selected_previous) {
      previous_segment_digest = selected_previous;
    }
    if (segment.at("schema") != nlohmann::json(kAuditLogSchema) ||
        selected_id != expected_id ||
        segment.at("app") != config.app || !segment.at("closed_ms").is_null() ||
        selected_previous != previous_segment_digest) {
      fail("audit segment header mismatch: " + path.string());
    }
    (void)unsigned_value(segment.at("opened_ms"), "audit opened timestamp");

    std::string segment_payload(lines.front());
    segment_payload.push_back('\n');
    std::size_t segment_records = 0;
    std::size_t segment_record_bytes = 0;
    bool sealed = false;
    for (std::size_t index = 1; index < lines.size(); ++index) {
      const nlohmann::json document = parse_line(lines[index], path, index + 1);
      if (document.contains("segmentClose")) {
        if (index + 1 != lines.size()) {
          fail("audit close line must be final");
        }
        exact_keys(document, {"segmentClose"}, "audit close line");
        const nlohmann::json &close = document.at("segmentClose");
        exact_keys(close, {"segmentId", "closed_ms", "segmentDigest"},
                   "audit close document");
        const std::string digest =
            text_value(close.at("segmentDigest"), "audit segment digest");
        if (!valid_digest(digest) || close.at("segmentId") != selected_id ||
            digest != sha256_digest(segment_payload)) {
          fail("audit segment close mismatch: " + path.string());
        }
        (void)unsigned_value(close.at("closed_ms"), "audit closed timestamp");
        previous_segment_digest = digest;
        sealed = true;
        continue;
      }
      exact_keys(document,
                 {"offset", "prevRecordDigest", "record", "recordDigest"},
                 "audit record line");
      const std::uint64_t offset =
          unsigned_value(document.at("offset"), "audit record offset", 1);
      const std::optional<std::string> selected_record_previous =
          digest_or_null(document.at("prevRecordDigest"),
                         "audit previous record digest");
      if (records.empty()) {
        next_offset = offset;
        previous_record_digest = selected_record_previous;
      }
      if (offset != next_offset ||
          selected_record_previous != previous_record_digest) {
        fail("audit record chain is discontinuous");
      }
      nlohmann::json material = {
          {"offset", offset},
          {"prevRecordDigest",
           selected_record_previous ? nlohmann::json(*selected_record_previous)
                                    : nlohmann::json(nullptr)},
          {"record", document.at("record")}};
      const std::string record_digest =
          text_value(document.at("recordDigest"), "audit record digest");
      if (!valid_digest(record_digest) ||
          record_digest != sha256_digest(material.dump())) {
        fail("audit record digest mismatch");
      }
      control::AuditRecord record;
      try {
        record = control::audit_record_from_json(document.at("record"));
      } catch (const std::exception &error) {
        fail(std::string("invalid retained audit record: ") + error.what());
      }
      const std::size_t bytes = record.to_json().dump().size();
      records.push_back({std::move(record), bytes, path});
      retained_bytes += bytes;
      ++next_offset;
      previous_record_digest = record_digest;
      segment_payload.append(lines[index]);
      segment_payload.push_back('\n');
      ++segment_records;
      segment_record_bytes += bytes;
    }
    if (!sealed) {
      if (!last) {
        fail("only the final audit segment may be open");
      }
      active_stream.open(path, std::ios::binary | std::ios::app);
      if (!active_stream) {
        fail("cannot reopen active audit segment: " + path.string());
      }
      active_path = path;
      active_id = selected_id;
      active_payload = std::move(segment_payload);
      active_records = segment_records;
      active_record_bytes = segment_record_bytes;
    }
  }

  void create_segment() {
    ++next_segment;
    const std::string identifier = segment_identifier(next_segment);
    const std::filesystem::path path = directory / (identifier + ".jsonl");
    const nlohmann::json header = {
        {"segment",
         {{"schema", kAuditLogSchema},
          {"segmentId", identifier},
          {"app", config.app},
          {"opened_ms", now()},
          {"closed_ms", nullptr},
          {"prevSegmentDigest",
           previous_segment_digest ? nlohmann::json(*previous_segment_digest)
                                   : nlohmann::json(nullptr)}}}};
    const std::string line = header.dump() + "\n";
#if defined(_WIN32)
    HANDLE created = CreateFileW(path.c_str(), GENERIC_WRITE,
                                  FILE_SHARE_READ | FILE_SHARE_WRITE,
                                 nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL,
                                 nullptr);
    if (created == INVALID_HANDLE_VALUE) {
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot create audit segment");
    }
    (void)CloseHandle(created);
#else
    const int created = ::open(
        path.c_str(), O_WRONLY | O_CREAT | O_EXCL
#if defined(O_CLOEXEC)
                          | O_CLOEXEC
#endif
#if defined(O_NOFOLLOW)
                          | O_NOFOLLOW
#endif
        ,
        static_cast<mode_t>(0600));
    if (created < 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot create audit segment");
    }
    (void)::close(created);
#endif
    secure_file(path);
    active_stream.open(path, std::ios::binary | std::ios::app);
    if (!active_stream) {
      fail("cannot open new audit segment: " + path.string());
    }
    active_stream.write(line.data(), static_cast<std::streamsize>(line.size()));
    active_stream.flush();
    if (!active_stream) {
      fail("cannot write new audit segment: " + path.string());
    }
    sync_file(path);
    sync_directory(directory);
    active_path = path;
    active_id = identifier;
    active_payload = line;
    active_records = 0;
    active_record_bytes = 0;
  }

  void seal_active() {
    if (!active_path) {
      return;
    }
    const std::string digest = sha256_digest(active_payload);
    const nlohmann::json close = {
        {"segmentClose",
         {{"segmentId", active_id},
          {"closed_ms", now()},
          {"segmentDigest", digest}}}};
    const std::string line = close.dump() + "\n";
    active_stream.write(line.data(), static_cast<std::streamsize>(line.size()));
    active_stream.flush();
    if (!active_stream) {
      fail("cannot close active audit segment");
    }
    sync_file(*active_path);
    active_stream.close();
    previous_segment_digest = digest;
    active_path.reset();
    active_id.clear();
    active_payload.clear();
    active_records = 0;
    active_record_bytes = 0;
  }

  void retire_oldest_segments() {
    while (records.size() > config.max_records ||
           retained_bytes > config.max_bytes) {
      if (records.empty()) {
        fail("audit retention cannot satisfy its bound");
      }
      const std::filesystem::path oldest = records.front().path;
      if (active_path && oldest == *active_path) {
        fail("active audit segment alone exceeds retention");
      }
      if (!std::filesystem::remove(oldest)) {
        fail("cannot retire missing audit segment: " + oldest.string());
      }
      for (const StoredRecord &record : records) {
        if (record.path == oldest) {
          retained_bytes -= record.bytes;
        }
      }
      const auto first_removed = std::remove_if(
          records.begin(), records.end(), [&oldest](const StoredRecord &record) {
            return record.path == oldest;
          });
      records.erase(first_removed, records.end());
      sync_directory(directory);
    }
  }

  void append(const std::vector<control::AuditRecord> &selected) {
    if (closed || failed) {
      fail("audit segment store is closed");
    }
    if (selected.empty()) {
      throw std::invalid_argument(
          "audit segment append requires a non-empty record vector");
    }
    std::size_t encoded_size = 0;
    const bool contains_marker =
        std::any_of(selected.begin(), selected.end(),
                    [](const control::AuditRecord &record) {
                      return record.event == "replay.marker";
                    });
    for (const control::AuditRecord &record : selected) {
      encoded_size += record.to_json().dump().size();
    }
    if (active_path &&
        (contains_marker ||
         active_records + selected.size() > config.max_segment_records ||
         active_record_bytes + encoded_size > config.max_segment_bytes)) {
      seal_active();
    }
    if (!active_path) {
      create_segment();
    }
    std::uint64_t selected_offset = next_offset;
    std::optional<std::string> selected_previous = previous_record_digest;
    std::string batch;
    std::vector<StoredRecord> additions;
    additions.reserve(selected.size());
    for (const control::AuditRecord &record : selected) {
      const nlohmann::json record_json = record.to_json();
      nlohmann::json material = {
          {"offset", selected_offset},
          {"prevRecordDigest",
           selected_previous ? nlohmann::json(*selected_previous)
                             : nlohmann::json(nullptr)},
          {"record", record_json}};
      const std::string record_digest = sha256_digest(material.dump());
      material["recordDigest"] = record_digest;
      batch += material.dump();
      batch.push_back('\n');
      additions.push_back({record, record_json.dump().size(), *active_path});
      ++selected_offset;
      selected_previous = record_digest;
    }
    active_stream.write(batch.data(), static_cast<std::streamsize>(batch.size()));
    active_stream.flush();
    if (!active_stream) {
      fail("cannot append audit records");
    }
    sync_file(*active_path);
    next_offset = selected_offset;
    previous_record_digest = selected_previous;
    active_payload += batch;
    active_records += selected.size();
    active_record_bytes += encoded_size;
    for (StoredRecord &record : additions) {
      retained_bytes += record.bytes;
      records.push_back(std::move(record));
    }
    if (contains_marker) {
      seal_active();
      retire_oldest_segments();
    }
  }

  void poison() noexcept {
    failed = true;
    active_stream.close();
  }

  void close() noexcept {
    if (closed) {
      return;
    }
    closed = true;
    if (failed) {
      active_stream.close();
    } else {
      try {
        seal_active();
      } catch (...) {
        active_stream.close();
      }
    }
#if defined(_WIN32)
    if (lock_handle != INVALID_HANDLE_VALUE) {
      (void)CloseHandle(lock_handle);
      lock_handle = INVALID_HANDLE_VALUE;
    }
#else
    if (lock_descriptor >= 0) {
      (void)::flock(lock_descriptor, LOCK_UN);
      (void)::close(lock_descriptor);
      lock_descriptor = -1;
    }
#endif
  }

  AuditStorageConfig config;
  std::filesystem::path directory;
  std::function<std::uint64_t()> clock;
  std::vector<StoredRecord> records;
  std::size_t retained_bytes = 0;
  std::uint64_t next_segment = 0;
  std::uint64_t next_offset = 1;
  std::optional<std::string> previous_record_digest;
  std::optional<std::string> previous_segment_digest;
  std::ofstream active_stream;
  std::optional<std::filesystem::path> active_path;
  std::string active_id;
  std::string active_payload;
  std::size_t active_records = 0;
  std::size_t active_record_bytes = 0;
  bool closed = false;
  bool failed = false;
#if defined(_WIN32)
  HANDLE lock_handle = INVALID_HANDLE_VALUE;
#else
  int lock_descriptor = -1;
#endif
};

AuditSegmentStore::AuditSegmentStore(AuditStorageConfig config) {
  if (config.app.empty() || config.app.size() > 256 ||
      config.app.find('\0') != std::string::npos) {
    throw std::invalid_argument(
        "audit application identity must be bounded text");
  }
  if (config.state_directory.empty()) {
    throw std::invalid_argument("audit state directory must not be empty");
  }
  if (config.max_records < 2 ||
      config.max_records > control::kDefaultMaximumAuditRecords) {
    throw std::invalid_argument("audit storage record bound is invalid");
  }
  if (config.max_bytes < control::kMinimumMaximumAuditBytes ||
      config.max_bytes > control::kDefaultMaximumAuditBytes) {
    throw std::invalid_argument("audit storage byte bound is invalid");
  }
  if (config.max_segment_records == 0 ||
      config.max_segment_records > config.max_records) {
    throw std::invalid_argument("audit segment record bound is invalid");
  }
  if (config.max_segment_bytes < kMinimumMaximumAuditSegmentBytes ||
      config.max_segment_bytes > config.max_bytes) {
    throw std::invalid_argument("audit segment byte bound is invalid");
  }
  impl_ = std::make_unique<Impl>(std::move(config));
  try {
    secure_directory(impl_->config.state_directory);
    secure_directory(impl_->directory);
    impl_->acquire_lock();
    impl_->recover();
  } catch (...) {
    impl_->close();
    throw;
  }
}

AuditSegmentStore::~AuditSegmentStore() = default;
AuditSegmentStore::AuditSegmentStore(AuditSegmentStore &&) noexcept = default;
AuditSegmentStore &
AuditSegmentStore::operator=(AuditSegmentStore &&) noexcept = default;

const std::filesystem::path &AuditSegmentStore::directory() const noexcept {
  return impl_->directory;
}

std::vector<control::AuditRecord> AuditSegmentStore::records() const {
  std::vector<control::AuditRecord> output;
  output.reserve(impl_->records.size());
  for (const Impl::StoredRecord &record : impl_->records) {
    output.push_back(record.record);
  }
  return output;
}

std::size_t AuditSegmentStore::count() const noexcept {
  return impl_->records.size();
}

std::size_t AuditSegmentStore::retained_bytes() const noexcept {
  return impl_->retained_bytes;
}

void AuditSegmentStore::append(
    const std::vector<control::AuditRecord> &records) {
  try {
    impl_->append(records);
  } catch (const control::AuditError &) {
    throw; // record validation rethrew clean as std::invalid_argument
           // before the avui::Error re-rooting; keep that.
  } catch (const std::invalid_argument &) {
    throw;
  } catch (...) {
    impl_->poison();
    throw;
  }
}

void AuditSegmentStore::close() noexcept { impl_->close(); }

} // namespace avui::persistence
