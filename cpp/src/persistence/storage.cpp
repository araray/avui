#include <avui/persistence/storage.hpp>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cstdlib>
#include <fstream>
#include <limits>
#include <mutex>
#include <stdexcept>
#include <system_error>
#include <utility>
#include <vector>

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

bool safe_segment(std::string_view value) noexcept {
  if (value.empty() || value.size() > 128 || value == "." || value == "..") {
    return false;
  }
  for (std::size_t index = 0; index < value.size(); ++index) {
    const unsigned char character = static_cast<unsigned char>(value[index]);
    const bool alphanumeric = (character >= 'a' && character <= 'z') ||
                              (character >= 'A' && character <= 'Z') ||
                              (character >= '0' && character <= '9');
    if (!alphanumeric && (index == 0 || (character != '.' && character != '_' &&
                                         character != '-'))) {
      return false;
    }
  }
  return true;
}

void require_segment(std::string_view value, std::string_view label) {
  if (!safe_segment(value)) {
    throw std::invalid_argument(std::string(label) +
                                " must be a safe bounded path segment");
  }
}

std::optional<std::filesystem::path> environment_path(const char *name) {
  const char *value = std::getenv(name);
  if (value == nullptr || *value == '\0') {
    return std::nullopt;
  }
  return std::filesystem::path(value);
}

StoragePlatform native_platform() noexcept {
#if defined(_WIN32)
  return StoragePlatform::Windows;
#elif defined(__APPLE__)
  return StoragePlatform::Macos;
#else
  return StoragePlatform::Xdg;
#endif
}

StorageEnvironment native_environment() {
  StorageEnvironment environment;
#if defined(_WIN32)
  environment.home =
      environment_path("USERPROFILE").value_or(std::filesystem::path{});
#else
  environment.home = environment_path("HOME").value_or(std::filesystem::path{});
#endif
  environment.xdg_state_home = environment_path("XDG_STATE_HOME");
  environment.local_app_data = environment_path("LOCALAPPDATA");
  return environment;
}

void secure_directory(const std::filesystem::path &directory) {
  std::error_code status_error;
  const auto before = std::filesystem::symlink_status(directory, status_error);
  if (!status_error && std::filesystem::is_symlink(before)) {
    throw std::filesystem::filesystem_error(
        "snapshot directory must not be a symlink", directory,
        std::make_error_code(std::errc::too_many_symbolic_link_levels));
  }
  std::filesystem::create_directories(directory);
  const auto after = std::filesystem::symlink_status(directory);
  if (std::filesystem::is_symlink(after) ||
      !std::filesystem::is_directory(after)) {
    throw std::filesystem::filesystem_error(
        "snapshot directory must be a directory, not a symlink", directory,
        std::make_error_code(std::errc::not_a_directory));
  }
#if !defined(_WIN32)
  if (::chmod(directory.c_str(), static_cast<mode_t>(0700)) != 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot secure snapshot directory");
  }
#endif
}

#if !defined(_WIN32)
int no_follow_flag() noexcept {
#if defined(O_NOFOLLOW)
  return O_NOFOLLOW;
#else
  return 0;
#endif
}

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
                            "cannot open snapshot directory for sync");
  }
  if (::fsync(descriptor) != 0) {
    const int saved_errno = errno;
    (void)::close(descriptor);
    throw std::system_error(saved_errno, std::generic_category(),
                            "cannot sync snapshot directory");
  }
  if (::close(descriptor) != 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot close snapshot directory");
  }
}
#endif

std::string read_bounded(const std::filesystem::path &path,
                         std::size_t ceiling) {
#if defined(_WIN32)
  const std::uintmax_t file_size = std::filesystem::file_size(path);
  if (file_size > ceiling) {
    throw SnapshotError(SnapshotErrorCode::Oversize,
                        "snapshot exceeds the configured size ceiling");
  }
  std::ifstream input(path, std::ios::binary);
  if (!input) {
    throw std::filesystem::filesystem_error(
        "cannot open snapshot", path,
        std::make_error_code(std::errc::io_error));
  }
  std::string payload(static_cast<std::size_t>(file_size), '\0');
  input.read(payload.data(), static_cast<std::streamsize>(payload.size()));
  if (!input || input.peek() != std::char_traits<char>::eof()) {
    throw std::filesystem::filesystem_error(
        "snapshot changed while being read", path,
        std::make_error_code(std::errc::io_error));
  }
  return payload;
#else
  const int descriptor =
      ::open(path.c_str(), O_RDONLY | close_on_exec_flag() | no_follow_flag());
  if (descriptor < 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot open snapshot");
  }
  struct stat status {};
  if (::fstat(descriptor, &status) != 0 || status.st_size < 0) {
    const int saved_errno = errno == 0 ? EIO : errno;
    (void)::close(descriptor);
    throw std::system_error(saved_errno, std::generic_category(),
                            "cannot inspect snapshot");
  }
  const auto file_size = static_cast<std::uintmax_t>(status.st_size);
  if (file_size > ceiling) {
    (void)::close(descriptor);
    throw SnapshotError(SnapshotErrorCode::Oversize,
                        "snapshot exceeds the configured size ceiling");
  }
  std::string payload(static_cast<std::size_t>(file_size), '\0');
  std::size_t offset = 0;
  while (offset < payload.size()) {
    const ssize_t count =
        ::read(descriptor, payload.data() + offset, payload.size() - offset);
    if (count < 0 && errno == EINTR) {
      continue;
    }
    if (count <= 0) {
      const int saved_errno = count < 0 ? errno : EIO;
      (void)::close(descriptor);
      throw std::system_error(saved_errno, std::generic_category(),
                              "snapshot changed while being read");
    }
    offset += static_cast<std::size_t>(count);
  }
  if (::close(descriptor) != 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot close snapshot");
  }
  return payload;
#endif
}

#if defined(_WIN32)
std::filesystem::path
unique_windows_temporary(const std::filesystem::path &target, HANDLE &handle) {
  static std::atomic<std::uint64_t> counter{0};
  for (std::size_t attempt = 0; attempt < 128; ++attempt) {
    const std::filesystem::path candidate =
        target.parent_path() / (L"." + target.filename().wstring() + L".tmp-" +
                                std::to_wstring(GetCurrentProcessId()) + L"-" +
                                std::to_wstring(++counter));
    handle = CreateFileW(candidate.c_str(), GENERIC_WRITE, FILE_SHARE_READ,
                         nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL,
                         nullptr);
    if (handle != INVALID_HANDLE_VALUE) {
      return candidate;
    }
    if (GetLastError() != ERROR_FILE_EXISTS) {
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot create snapshot temporary file");
    }
  }
  throw std::runtime_error("cannot allocate a unique snapshot temporary file");
}
#endif

void atomic_replace(const std::filesystem::path &target,
                    std::string_view payload, StorageFaultStep temp_synced,
                    StorageFaultStep before_replace,
                    const StorageFaultInjector &fault_injector) {
#if defined(_WIN32)
  HANDLE handle = INVALID_HANDLE_VALUE;
  const std::filesystem::path temporary =
      unique_windows_temporary(target, handle);
  try {
    std::size_t offset = 0;
    while (offset < payload.size()) {
      const std::size_t remaining = payload.size() - offset;
      const DWORD chunk = static_cast<DWORD>(
          std::min<std::size_t>(remaining, std::numeric_limits<DWORD>::max()));
      DWORD written = 0;
      if (!WriteFile(handle, payload.data() + offset, chunk, &written,
                     nullptr) ||
          written == 0) {
        throw std::system_error(static_cast<int>(GetLastError()),
                                std::system_category(),
                                "cannot write snapshot temporary file");
      }
      offset += written;
    }
    if (!FlushFileBuffers(handle)) {
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot sync snapshot temporary file");
    }
    if (!CloseHandle(handle)) {
      handle = INVALID_HANDLE_VALUE;
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot close snapshot temporary file");
    }
    handle = INVALID_HANDLE_VALUE;
    if (fault_injector) {
      fault_injector(temp_synced);
      fault_injector(before_replace);
    }
    if (!MoveFileExW(temporary.c_str(), target.c_str(),
                     MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot replace snapshot atomically");
    }
  } catch (...) {
    if (handle != INVALID_HANDLE_VALUE) {
      (void)CloseHandle(handle);
    }
    std::error_code ignored;
    std::filesystem::remove(temporary, ignored);
    throw;
  }
#else
  std::string pattern = (target.parent_path() /
                         ("." + target.filename().string() + ".tmp-XXXXXX"))
                            .string();
  std::vector<char> writable(pattern.begin(), pattern.end());
  writable.push_back('\0');
  int descriptor = ::mkstemp(writable.data());
  if (descriptor < 0) {
    throw std::system_error(errno, std::generic_category(),
                            "cannot create snapshot temporary file");
  }
  const std::filesystem::path temporary(writable.data());
  try {
    if (::fchmod(descriptor, static_cast<mode_t>(0600)) != 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot secure snapshot temporary file");
    }
    std::size_t offset = 0;
    while (offset < payload.size()) {
      const ssize_t count =
          ::write(descriptor, payload.data() + offset, payload.size() - offset);
      if (count < 0 && errno == EINTR) {
        continue;
      }
      if (count <= 0) {
        throw std::system_error(count < 0 ? errno : EIO,
                                std::generic_category(),
                                "cannot write snapshot temporary file");
      }
      offset += static_cast<std::size_t>(count);
    }
    if (::fsync(descriptor) != 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot sync snapshot temporary file");
    }
    if (::close(descriptor) != 0) {
      descriptor = -1;
      throw std::system_error(errno, std::generic_category(),
                              "cannot close snapshot temporary file");
    }
    descriptor = -1;
    if (fault_injector) {
      fault_injector(temp_synced);
    }
    sync_directory(target.parent_path());
    if (fault_injector) {
      fault_injector(before_replace);
    }
    if (::rename(temporary.c_str(), target.c_str()) != 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot replace snapshot atomically");
    }
    sync_directory(target.parent_path());
  } catch (...) {
    if (descriptor >= 0) {
      (void)::close(descriptor);
    }
    (void)::unlink(temporary.c_str());
    throw;
  }
#endif
}

StorageDiagnostic
diagnostic(StorageDiagnosticCode code, std::string message,
           std::optional<std::filesystem::path> path = std::nullopt) {
  return StorageDiagnostic{code, std::move(message), std::move(path)};
}

} // namespace

SnapshotPaths SnapshotPaths::for_instance(std::string_view app,
                                          std::string_view instance_id) const {
  require_segment(app, "application identity");
  require_segment(instance_id, "instance identity");
  std::filesystem::path selected;
  const std::string conventional = std::string(app) + ".snapshot.json";
  if (primary.filename() == conventional) {
    selected = directory / (std::string(app) + ".snapshot." +
                            std::string(instance_id) + ".json");
  } else {
    selected = primary.parent_path() /
               (primary.stem().string() + "." + std::string(instance_id) +
                primary.extension().string());
  }
  return SnapshotPaths{
      directory, selected,
      selected.parent_path() / (selected.filename().string() + ".bak"),
      directory /
          (std::string(app) + "." + std::string(instance_id) + ".lock")};
}

SnapshotPaths
resolve_snapshot_paths(std::string_view app,
                       std::optional<std::filesystem::path> state_path) {
  return resolve_snapshot_paths(app, native_platform(), native_environment(),
                                std::move(state_path));
}

SnapshotPaths
resolve_snapshot_paths(std::string_view app, StoragePlatform platform,
                       const StorageEnvironment &environment,
                       std::optional<std::filesystem::path> state_path) {
  require_segment(app, "application identity");
  std::filesystem::path directory;
  std::filesystem::path primary;
  if (state_path.has_value()) {
    primary = std::move(*state_path);
    if (!primary.is_absolute()) {
      primary = std::filesystem::current_path() / primary;
    }
    primary = primary.lexically_normal();
    if (primary.filename().empty() || primary.filename() == "." ||
        primary.filename() == "..") {
      throw std::invalid_argument("state path must name a snapshot file");
    }
    directory = primary.parent_path();
  } else {
    std::filesystem::path root;
    switch (platform) {
    case StoragePlatform::Windows:
      if (!environment.local_app_data.has_value() ||
          !environment.local_app_data->is_absolute()) {
        throw std::invalid_argument(
            "LOCALAPPDATA is required and must be absolute");
      }
      root = *environment.local_app_data;
      break;
    case StoragePlatform::Macos:
      if (environment.home.empty() || !environment.home.is_absolute()) {
        throw std::invalid_argument("home directory must be absolute");
      }
      root = environment.home / "Library" / "Application Support";
      break;
    case StoragePlatform::Xdg:
      if (environment.xdg_state_home.has_value()) {
        if (!environment.xdg_state_home->is_absolute()) {
          throw std::invalid_argument("XDG_STATE_HOME must be absolute");
        }
        root = *environment.xdg_state_home;
      } else {
        if (environment.home.empty() || !environment.home.is_absolute()) {
          throw std::invalid_argument("home directory must be absolute");
        }
        root = environment.home / ".local" / "state";
      }
      break;
    default:
      throw std::invalid_argument(
          "storage platform must be a known StoragePlatform");
    }
    directory = root / "avui" / std::string(app);
    primary = directory / (std::string(app) + ".snapshot.json");
  }
  return SnapshotPaths{directory, primary,
                       primary.parent_path() /
                           (primary.filename().string() + ".bak"),
                       directory / (std::string(app) + ".lock")};
}

const char *to_string(StorageDiagnosticCode code) noexcept {
  switch (code) {
  case StorageDiagnosticCode::PersistenceDisabled:
    return "persistence-disabled";
  case StorageDiagnosticCode::LockContended:
    return "lock-contended";
  case StorageDiagnosticCode::PerInstance:
    return "per-instance";
  case StorageDiagnosticCode::Oversize:
    return "oversize";
  case StorageDiagnosticCode::InvalidSnapshot:
    return "invalid-snapshot";
  case StorageDiagnosticCode::IoError:
    return "io-error";
  case StorageDiagnosticCode::PrimaryInvalid:
    return "primary-invalid";
  case StorageDiagnosticCode::BackupFallback:
    return "backup-fallback";
  case StorageDiagnosticCode::BackupInvalid:
    return "backup-invalid";
  case StorageDiagnosticCode::PermissionGap:
    return "permission-gap";
  }
  return "unknown";
}

struct SnapshotStore::Impl final {
  explicit Impl(SnapshotStorageConfig selected_config, SnapshotPaths selected)
      : config(std::move(selected_config)), paths(std::move(selected)) {}

  ~Impl() { close(); }

  bool acquire_lock(const std::filesystem::path &path) {
#if defined(_WIN32)
    // flock-equivalent: shared handle, exclusivity via the byte-range
    // lock (the share-mode-0 form blocked readers on Windows).
    HANDLE selected = CreateFileW(path.c_str(), GENERIC_READ | GENERIC_WRITE,
                                  FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                                  OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (selected == INVALID_HANDLE_VALUE) {
      throw std::system_error(static_cast<int>(GetLastError()),
                              std::system_category(),
                              "cannot acquire snapshot lock");
    }
    // flock-faithful: the exclusive range sits far past the one-line
    // owner record, so mutual exclusion works while ordinary readers of
    // the lock file (tests, diagnostics) are never blocked — POSIX flock
    // never blocks reads either.
    OVERLAPPED lock_overlapped{};
    lock_overlapped.Offset = 0x7F000000;
    if (!LockFileEx(selected, LOCKFILE_EXCLUSIVE_LOCK |
                                  LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0,
                    &lock_overlapped)) {
      const DWORD error = GetLastError();
      (void)CloseHandle(selected);
      if (error == ERROR_SHARING_VIOLATION || error == ERROR_LOCK_VIOLATION) {
        return false;
      }
      throw std::system_error(static_cast<int>(error), std::system_category(),
                              "cannot acquire snapshot lock");
    }
    try {
      LARGE_INTEGER start{};
      if (!SetFilePointerEx(selected, start, nullptr, FILE_BEGIN) ||
          !SetEndOfFile(selected)) {
        throw std::system_error(static_cast<int>(GetLastError()),
                                std::system_category(),
                                "cannot reset snapshot lock file");
      }
      const std::string contents = config.instance_id + "\n";
      DWORD written = 0;
      if (!WriteFile(selected, contents.data(),
                     static_cast<DWORD>(contents.size()), &written, nullptr) ||
          written != contents.size() || !FlushFileBuffers(selected)) {
        throw std::system_error(static_cast<int>(GetLastError()),
                                std::system_category(),
                                "cannot record snapshot lock owner");
      }
      lock_handle = selected;
      return true;
    } catch (...) {
      (void)CloseHandle(selected);
      throw;
    }
#else
    const int selected =
        ::open(path.c_str(),
               O_RDWR | O_CREAT | close_on_exec_flag() | no_follow_flag(),
               static_cast<mode_t>(0600));
    if (selected < 0) {
      throw std::system_error(errno, std::generic_category(),
                              "cannot open snapshot lock");
    }
    if (::flock(selected, LOCK_EX | LOCK_NB) != 0) {
      const int saved_errno = errno;
      (void)::close(selected);
      if (saved_errno == EWOULDBLOCK || saved_errno == EAGAIN) {
        return false;
      }
      throw std::system_error(saved_errno, std::generic_category(),
                              "cannot acquire snapshot lock");
    }
    try {
      if (::fchmod(selected, static_cast<mode_t>(0600)) != 0 ||
          ::ftruncate(selected, 0) != 0 || ::lseek(selected, 0, SEEK_SET) < 0) {
        throw std::system_error(errno, std::generic_category(),
                                "cannot reset snapshot lock file");
      }
      const std::string contents = config.instance_id + "\n";
      std::size_t offset = 0;
      while (offset < contents.size()) {
        const ssize_t count = ::write(selected, contents.data() + offset,
                                      contents.size() - offset);
        if (count < 0 && errno == EINTR) {
          continue;
        }
        if (count <= 0) {
          throw std::system_error(count < 0 ? errno : EIO,
                                  std::generic_category(),
                                  "cannot record snapshot lock owner");
        }
        offset += static_cast<std::size_t>(count);
      }
      if (::fsync(selected) != 0) {
        throw std::system_error(errno, std::generic_category(),
                                "cannot sync snapshot lock owner");
      }
      lock_descriptor = selected;
      return true;
    } catch (...) {
      (void)::flock(selected, LOCK_UN);
      (void)::close(selected);
      throw;
    }
#endif
  }

  void close() noexcept {
    active = false;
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

  SnapshotStorageConfig config;
  SnapshotPaths paths;
  bool active = false;
  bool shared = false;
  mutable std::mutex access;
  std::vector<StorageDiagnostic> diagnostics;
#if defined(_WIN32)
  HANDLE lock_handle = INVALID_HANDLE_VALUE;
#else
  int lock_descriptor = -1;
#endif
};

SnapshotStore::SnapshotStore(SnapshotStorageConfig config,
                             std::optional<SnapshotPaths> paths) {
  require_segment(config.app, "application identity");
  require_segment(config.instance_id, "instance identity");
  if (config.multi_instance != MultiInstancePolicy::Disable &&
      config.multi_instance != MultiInstancePolicy::PerInstance) {
    throw std::invalid_argument(
        "multi-instance policy must be a known MultiInstancePolicy");
  }
  if (config.max_size_bytes < kMinimumMaxSnapshotBytes) {
    throw std::invalid_argument(
        "snapshot size ceiling must be at least 1024 bytes");
  }
  SnapshotPaths selected =
      paths.has_value() ? std::move(*paths)
                        : resolve_snapshot_paths(config.app, config.state_path);
  impl_ = std::make_unique<Impl>(std::move(config), std::move(selected));
  try {
    secure_directory(impl_->paths.directory);
    if (impl_->acquire_lock(impl_->paths.lock)) {
      impl_->active = true;
      impl_->shared = true;
    } else {
      impl_->diagnostics.push_back(
          diagnostic(StorageDiagnosticCode::LockContended,
                     "shared snapshot lock is held by another instance",
                     impl_->paths.lock));
      if (impl_->config.multi_instance == MultiInstancePolicy::PerInstance) {
        impl_->paths = impl_->paths.for_instance(impl_->config.app,
                                                 impl_->config.instance_id);
        if (impl_->acquire_lock(impl_->paths.lock)) {
          impl_->active = true;
          impl_->diagnostics.push_back(
              diagnostic(StorageDiagnosticCode::PerInstance,
                         "using a per-instance snapshot after shared-lock "
                         "contention",
                         impl_->paths.primary));
        }
      }
      if (!impl_->active) {
        impl_->diagnostics.push_back(
            diagnostic(StorageDiagnosticCode::PersistenceDisabled,
                       "snapshot persistence is disabled for this instance"));
      }
    }
  } catch (const std::exception &error) {
    impl_->diagnostics.push_back(diagnostic(
        StorageDiagnosticCode::IoError,
        std::string("snapshot storage initialization failed: ") + error.what(),
        impl_->paths.directory));
  }
#if defined(_WIN32)
  impl_->diagnostics.push_back(
      diagnostic(StorageDiagnosticCode::PermissionGap,
                 "POSIX snapshot permission enforcement is unavailable",
                 impl_->paths.directory));
#endif
}

SnapshotStore::~SnapshotStore() = default;
SnapshotStore::SnapshotStore(SnapshotStore &&) noexcept = default;
SnapshotStore &SnapshotStore::operator=(SnapshotStore &&) noexcept = default;

const SnapshotPaths &SnapshotStore::paths() const noexcept {
  return impl_->paths;
}

bool SnapshotStore::active() const noexcept {
  return impl_ != nullptr && impl_->active;
}

bool SnapshotStore::shared() const noexcept {
  return active() && impl_->shared;
}

const std::vector<StorageDiagnostic> &
SnapshotStore::diagnostics() const noexcept {
  return impl_->diagnostics;
}

LoadResult SnapshotStore::load() const {
  std::lock_guard<std::mutex> access(impl_->access);
  if (!active()) {
    return LoadResult{std::nullopt, LoadSource::None, impl_->diagnostics};
  }
  std::vector<StorageDiagnostic> diagnostics;
  try {
    if (std::filesystem::exists(impl_->paths.primary)) {
      const std::string payload =
          read_bounded(impl_->paths.primary, impl_->config.max_size_bytes);
      return LoadResult{decode_snapshot(payload, impl_->config.app,
                                        impl_->config.max_size_bytes),
                        LoadSource::Primary,
                        {}};
    }
  } catch (const std::exception &error) {
    diagnostics.push_back(
        diagnostic(StorageDiagnosticCode::PrimaryInvalid,
                   std::string("primary snapshot is unreadable or invalid: ") +
                       error.what(),
                   impl_->paths.primary));
  }
  try {
    if (std::filesystem::exists(impl_->paths.backup)) {
      const std::string payload =
          read_bounded(impl_->paths.backup, impl_->config.max_size_bytes);
      SnapshotEnvelope snapshot = decode_snapshot(payload, impl_->config.app,
                                                  impl_->config.max_size_bytes);
      diagnostics.push_back(diagnostic(StorageDiagnosticCode::BackupFallback,
                                       "loaded last-known-good snapshot backup",
                                       impl_->paths.backup));
      return LoadResult{std::move(snapshot), LoadSource::Backup,
                        std::move(diagnostics)};
    }
  } catch (const std::exception &error) {
    diagnostics.push_back(
        diagnostic(StorageDiagnosticCode::BackupInvalid,
                   std::string("backup snapshot is unreadable or invalid: ") +
                       error.what(),
                   impl_->paths.backup));
  }
  return LoadResult{std::nullopt, LoadSource::None, std::move(diagnostics)};
}

WriteResult SnapshotStore::write(const SnapshotEnvelope &snapshot) {
  std::lock_guard<std::mutex> access(impl_->access);
  if (!active()) {
    return WriteResult{WriteStatus::Disabled, 0, impl_->diagnostics};
  }
  std::string payload;
  try {
    payload =
        encode_snapshot(snapshot, std::numeric_limits<std::size_t>::max());
  } catch (const SnapshotError &error) {
    return WriteResult{
        WriteStatus::Failed,
        0,
        {diagnostic(StorageDiagnosticCode::InvalidSnapshot,
                    std::string("snapshot serialization failed: ") +
                        error.what())}};
  }
  if (payload.size() > impl_->config.max_size_bytes) {
    return WriteResult{
        WriteStatus::Oversize,
        payload.size(),
        {diagnostic(StorageDiagnosticCode::Oversize,
                    "snapshot exceeds the configured size ceiling; previous "
                    "primary and backup were preserved",
                    impl_->paths.primary)}};
  }

  std::vector<StorageDiagnostic> diagnostics;
  try {
    if (std::filesystem::exists(impl_->paths.primary)) {
      std::optional<std::string> previous;
      try {
        std::string candidate =
            read_bounded(impl_->paths.primary, impl_->config.max_size_bytes);
        (void)decode_snapshot(candidate, impl_->config.app,
                              impl_->config.max_size_bytes);
        previous = std::move(candidate);
      } catch (const std::exception &error) {
        diagnostics.push_back(
            diagnostic(StorageDiagnosticCode::PrimaryInvalid,
                       std::string("previous primary was not valid and did not "
                                   "replace the last-known-good backup: ") +
                           error.what(),
                       impl_->paths.primary));
      }
      if (previous.has_value()) {
        atomic_replace(impl_->paths.backup, *previous,
                       StorageFaultStep::BackupTempSynced,
                       StorageFaultStep::BeforeBackupReplace,
                       impl_->config.fault_injector);
      }
    }
    atomic_replace(
        impl_->paths.primary, payload, StorageFaultStep::PrimaryTempSynced,
        StorageFaultStep::BeforePrimaryReplace, impl_->config.fault_injector);
    return WriteResult{WriteStatus::Written, payload.size(),
                       std::move(diagnostics)};
  } catch (const std::exception &error) {
    diagnostics.push_back(
        diagnostic(StorageDiagnosticCode::IoError,
                   std::string("atomic snapshot write failed: ") + error.what(),
                   impl_->paths.primary));
    return WriteResult{WriteStatus::Failed, payload.size(),
                       std::move(diagnostics)};
  }
}

void SnapshotStore::close() noexcept {
  if (impl_ != nullptr) {
    std::lock_guard<std::mutex> access(impl_->access);
    impl_->close();
  }
}

SnapshotSaveCoalescer::SnapshotSaveCoalescer(SnapshotWriteCallback callback,
                                             std::uint64_t interval_ms)
    : callback_(std::move(callback)), interval_ms_(interval_ms) {
  if (!callback_) {
    throw std::invalid_argument("snapshot save callback must be callable");
  }
  if (interval_ms_ < kMinimumWriteIntervalMs) {
    throw std::invalid_argument(
        "snapshot write interval must be at least 1000 ms");
  }
}

void SnapshotSaveCoalescer::observe_time(std::uint64_t now_ms) {
  if (now_ms < last_now_ms_) {
    throw std::invalid_argument("snapshot coalescer requires monotonic time");
  }
  last_now_ms_ = now_ms;
}

void SnapshotSaveCoalescer::notify(const SnapshotEnvelope &snapshot,
                                   std::uint64_t now_ms) {
  observe_time(now_ms);
  pending_ = snapshot;
  if (!due_ms_.has_value()) {
    if (now_ms > std::numeric_limits<std::uint64_t>::max() - interval_ms_) {
      throw std::overflow_error("snapshot coalescer deadline overflow");
    }
    due_ms_ = now_ms + interval_ms_;
  }
}

std::optional<WriteResult> SnapshotSaveCoalescer::poll(std::uint64_t now_ms) {
  observe_time(now_ms);
  if (!pending_.has_value() || !due_ms_.has_value() || now_ms < *due_ms_) {
    return std::nullopt;
  }
  SnapshotEnvelope selected = std::move(*pending_);
  pending_.reset();
  due_ms_.reset();
  ++attempts_;
  return callback_(selected);
}

std::optional<WriteResult> SnapshotSaveCoalescer::flush_clean_exit(
    std::uint64_t now_ms, std::optional<SnapshotEnvelope> snapshot) {
  observe_time(now_ms);
  std::optional<SnapshotEnvelope> selected =
      snapshot.has_value() ? std::move(snapshot) : std::move(pending_);
  pending_.reset();
  due_ms_.reset();
  if (!selected.has_value()) {
    return std::nullopt;
  }
  ++attempts_;
  return callback_(*selected);
}

} // namespace avui::persistence
