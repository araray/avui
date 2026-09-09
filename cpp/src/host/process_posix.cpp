// POSIX process transport for the out-of-process `avui-host` binding —
// spec file 11 §12.3.3 (AVUI-ABI-015/016, AVUI-RUN-024).
#ifndef _WIN32

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <avui/host/process.hpp>

#include <algorithm>
#include <cerrno>
#include <condition_variable>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <mutex>
#include <spawn.h>
#include <string_view>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
#include <utility>

#ifdef __linux__
#include <sys/prctl.h>
#endif

extern char **environ;

namespace avui::host {
namespace {

#ifdef MSG_NOSIGNAL
constexpr int kSendFlags = MSG_NOSIGNAL;
#else
constexpr int kSendFlags = 0;
#endif

class FileActions {
public:
  FileActions() {
    if (::posix_spawn_file_actions_init(&value_) != 0) {
      throw HostProcessError("host file actions init failed");
    }
    initialized_ = true;
  }
  ~FileActions() {
    if (initialized_) {
      (void)::posix_spawn_file_actions_destroy(&value_);
    }
  }
  FileActions(const FileActions &) = delete;
  FileActions &operator=(const FileActions &) = delete;
  posix_spawn_file_actions_t *get() noexcept { return &value_; }

private:
  posix_spawn_file_actions_t value_{};
  bool initialized_ = false;
};

class SpawnAttributes {
public:
  SpawnAttributes() {
    if (::posix_spawnattr_init(&value_) != 0) {
      throw HostProcessError("host spawn attributes init failed");
    }
    initialized_ = true;
  }
  ~SpawnAttributes() {
    if (initialized_) {
      (void)::posix_spawnattr_destroy(&value_);
    }
  }
  SpawnAttributes(const SpawnAttributes &) = delete;
  SpawnAttributes &operator=(const SpawnAttributes &) = delete;
  posix_spawnattr_t *get() noexcept { return &value_; }

private:
  posix_spawnattr_t value_{};
  bool initialized_ = false;
};

class SocketPair {
public:
  SocketPair() {
    int socket_type = SOCK_STREAM;
#ifdef SOCK_CLOEXEC
    socket_type |= SOCK_CLOEXEC;
#endif
    if (::socketpair(AF_UNIX, socket_type, 0, descriptors_) != 0) {
      throw HostProcessError("host channel socketpair creation failed");
    }
#ifndef SOCK_CLOEXEC
    for (const int descriptor : descriptors_) {
      const int flags = ::fcntl(descriptor, F_GETFD);
      if (flags < 0 || ::fcntl(descriptor, F_SETFD, flags | FD_CLOEXEC) != 0) {
        close_parent();
        close_child();
        throw HostProcessError("host channel close-on-exec failed");
      }
    }
#endif
#ifdef SO_NOSIGPIPE
    const int enabled = 1;
    for (const int descriptor : descriptors_) {
      if (::setsockopt(descriptor, SOL_SOCKET, SO_NOSIGPIPE, &enabled,
                       sizeof(enabled)) != 0) {
        close_parent();
        close_child();
        throw HostProcessError("host channel signal suppression failed");
      }
    }
#endif
  }
  ~SocketPair() {
    close_parent();
    close_child();
  }
  SocketPair(const SocketPair &) = delete;
  SocketPair &operator=(const SocketPair &) = delete;
  int parent() const noexcept { return descriptors_[0]; }
  int child() const noexcept { return descriptors_[1]; }
  int release_parent() noexcept {
    const int selected = descriptors_[0];
    descriptors_[0] = -1;
    return selected;
  }
  void close_parent() noexcept {
    if (descriptors_[0] >= 0) {
      (void)::close(descriptors_[0]);
      descriptors_[0] = -1;
    }
  }
  void close_child() noexcept {
    if (descriptors_[1] >= 0) {
      (void)::close(descriptors_[1]);
      descriptors_[1] = -1;
    }
  }

private:
  int descriptors_[2]{-1, -1};
};

void require_spawn_action(int error) {
  if (error != 0) {
    throw HostProcessError("host spawn file action failed");
  }
}

// Bounded framed duplex over one socket descriptor. The reader and writer
// threads start on start(); every inbound event is posted onto the owner
// queue and never invoked synchronously. Destruction closes and joins.
class PosixFramedDuplex {
public:
  struct Callbacks {
    std::function<void(IpcDecodeBatch)> on_batch;
    std::function<void()> on_eof;
  };

  PosixFramedDuplex(Queue &queue, int descriptor, Callbacks callbacks,
                    std::size_t max_frame, std::size_t outbound_capacity,
                    std::size_t read_chunk_bytes)
      : queue_(queue), descriptor_(descriptor),
        callbacks_(std::move(callbacks)), decoder_(max_frame),
        outbound_(outbound_capacity, max_frame), max_frame_(max_frame),
        read_chunk_bytes_(read_chunk_bytes) {}

  ~PosixFramedDuplex() { close(); }

  PosixFramedDuplex(const PosixFramedDuplex &) = delete;
  PosixFramedDuplex &operator=(const PosixFramedDuplex &) = delete;

  void start() {
    try {
      reader_ = std::thread([this] { read_loop(); });
      writer_ = std::thread([this] { write_loop(); });
    } catch (...) {
      close();
      throw;
    }
  }

  IpcEnqueueResult send(IpcFrame frame) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (closing_) {
      return IpcEnqueueResult::Backpressure;
    }
    IpcEnqueueResult result =
        outbound_.enqueue({std::move(frame), IpcCoalescing::None, {}});
    if (result != IpcEnqueueResult::Backpressure) {
      condition_.notify_one();
    }
    return result;
  }

  // Half-close: the peer observes EOF (the normative host shutdown
  // trigger) while inbound draining continues.
  void close_write() noexcept {
    {
      std::lock_guard<std::mutex> lock(mutex_);
      if (write_closed_) {
        return;
      }
      write_closed_ = true;
      condition_.notify_all();
    }
    if (descriptor_ >= 0) {
      (void)::shutdown(descriptor_, SHUT_WR);
    }
  }

  void close() noexcept {
    begin_close();
    const std::thread::id current = std::this_thread::get_id();
    for (std::thread *thread : {&reader_, &writer_}) {
      if (thread->joinable() && thread->get_id() != current) {
        thread->join();
      }
    }
    if (descriptor_ >= 0) {
      (void)::close(descriptor_);
      descriptor_ = -1;
    }
  }

  void wait_reader_done() {
    std::unique_lock<std::mutex> lock(mutex_);
    condition_.wait(lock, [this] { return reader_done_; });
  }

private:
  void begin_close() noexcept {
    {
      std::lock_guard<std::mutex> lock(mutex_);
      if (closing_) {
        return;
      }
      closing_ = true;
      write_closed_ = true;
      condition_.notify_all();
    }
    if (descriptor_ >= 0) {
      (void)::shutdown(descriptor_, SHUT_RDWR);
    }
  }

  bool closing() {
    std::lock_guard<std::mutex> lock(mutex_);
    return closing_;
  }

  template <typename Fn> bool post(Lane lane, Fn fn) {
    Message message;
    message.lane = lane;
    message.fn = std::move(fn);
    const PostResult result = queue_.post(std::move(message));
    return result == PostResult::Accepted || result == PostResult::Coalesced;
  }

  void notify_eof() noexcept {
    std::lock_guard<std::mutex> lock(mutex_);
    if (eof_notified_) {
      return;
    }
    eof_notified_ = true;
    const auto callback = callbacks_.on_eof;
    // Lane 0 is admitted even under shutdown admission, so transport
    // closure can never be starved out (it drives host restoration).
    (void)post(Lane::Lifecycle, [callback] { callback(); });
  }

  void read_loop() noexcept {
    struct Completion {
      PosixFramedDuplex *owner;
      ~Completion() {
        std::lock_guard<std::mutex> lock(owner->mutex_);
        owner->reader_done_ = true;
        owner->condition_.notify_all();
      }
    } completion{this};
    try {
      std::vector<char> buffer(read_chunk_bytes_);
      while (true) {
        if (closing()) {
          return;
        }
        const ssize_t received =
            ::recv(descriptor_, buffer.data(), buffer.size(), 0);
        if (received < 0 && errno == EINTR) {
          continue;
        }
        if (received == 0) {
          notify_eof();
          return;
        }
        if (received < 0) {
          notify_eof();
          return;
        }
        IpcDecodeBatch batch = decoder_.feed(std::string_view(
            buffer.data(), static_cast<std::size_t>(received)));
        if (!batch.frames.empty() || !batch.errors.empty()) {
          const auto callback = callbacks_.on_batch;
          const bool posted =
              post(Lane::Provider,
                   [callback, selected = std::move(batch)]() mutable {
                     callback(std::move(selected));
                   });
          if (!posted) {
            return;
          }
        }
        if (decoder_.fatal()) {
          notify_eof();
          return;
        }
      }
    } catch (...) {
      notify_eof();
    }
  }

  void write_loop() noexcept {
    try {
      while (true) {
        std::optional<IpcQueuedFrame> queued;
        {
          std::unique_lock<std::mutex> lock(mutex_);
          condition_.wait(lock, [this] {
            return closing_ || write_closed_ || outbound_.size() != 0;
          });
          if (closing_ || (write_closed_ && outbound_.size() == 0)) {
            return;
          }
          queued = outbound_.take();
        }
        if (!queued.has_value()) {
          continue;
        }
        const std::vector<std::uint8_t> encoded =
            encode_ipc_frame(queued->frame, max_frame_);
        std::size_t offset = 0;
        while (offset < encoded.size()) {
          const ssize_t written = ::send(descriptor_, encoded.data() + offset,
                                         encoded.size() - offset, kSendFlags);
          if (written < 0 && errno == EINTR) {
            continue;
          }
          if (written <= 0) {
            notify_eof();
            return;
          }
          offset += static_cast<std::size_t>(written);
        }
      }
    } catch (...) {
      notify_eof();
    }
  }

  Queue &queue_;
  int descriptor_;
  Callbacks callbacks_;
  IpcFrameDecoder decoder_;
  IpcDeliveryQueue outbound_;
  std::size_t max_frame_;
  std::size_t read_chunk_bytes_;
  std::mutex mutex_;
  std::condition_variable condition_;
  bool closing_ = false;
  bool write_closed_ = false;
  bool reader_done_ = false;
  bool eof_notified_ = false;
  std::thread reader_;
  std::thread writer_;
};

class PosixHostTransport final : public HostTransport {
public:
  PosixHostTransport(Queue &queue, pid_t process_id, int descriptor,
                     HostTransportCallbacks callbacks,
                     const HostClientConfig &config,
                     std::size_t read_chunk_bytes)
      : process_id_(process_id) {
    PosixFramedDuplex::Callbacks duplex_callbacks;
    duplex_callbacks.on_batch = [callbacks](IpcDecodeBatch batch) {
      // Stream order matters: a fatal trailer must not overtake the
      // frames that preceded it, so frames are delivered first.
      for (IpcFrame &frame : batch.frames) {
        callbacks.on_frame(std::move(frame));
      }
      for (const IpcDecodeError &error : batch.errors) {
        callbacks.on_decode_error(error);
      }
    };
    duplex_callbacks.on_eof = [] {};
    duplex_ = std::make_unique<PosixFramedDuplex>(
        queue, descriptor, std::move(duplex_callbacks), config.max_frame,
        IpcDeliveryQueue::kDefaultCapacity, read_chunk_bytes);
    exit_callback_ = std::move(callbacks.on_exit);
    try {
      duplex_->start();
      waiter_ = std::thread([this, &queue] { wait_loop(queue); });
    } catch (...) {
      force_kill();
      join_waiter();
      throw;
    }
  }

  ~PosixHostTransport() override {
    force_kill();
    join_waiter();
    duplex_.reset();
  }

  std::int64_t pid() const noexcept override { return process_id_; }

  IpcEnqueueResult send(IpcFrame frame) override {
    return duplex_->send(std::move(frame));
  }

  void close_channel() noexcept override { duplex_->close_write(); }

  void request_terminate() noexcept override { signal_group(SIGTERM); }

  void force_kill() noexcept override {
    duplex_->close();
    signal_group(SIGKILL);
  }

private:
  void signal_group(int selected_signal) noexcept {
    if (::kill(-process_id_, selected_signal) != 0 && errno == ESRCH) {
      (void)::kill(process_id_, selected_signal);
    }
  }

  void wait_loop(Queue &queue) noexcept {
    int status = 0;
    pid_t waited = -1;
    do {
      waited = ::waitpid(process_id_, &status, 0);
    } while (waited < 0 && errno == EINTR);
    // Reap the process tree: descendants still holding the inherited
    // channel must not keep the reader (or the parent) alive.
    signal_group(SIGKILL);
    // Let the reader drain every kernel-buffered frame before the exit
    // is delivered, mirroring the isolated-view transport.
    duplex_->close();
    duplex_->wait_reader_done();
    HostClientExit exit;
    if (waited == process_id_) {
      if (WIFEXITED(status)) {
        exit.exit_code = WEXITSTATUS(status);
      } else if (WIFSIGNALED(status)) {
        exit.term_signal = WTERMSIG(status);
      }
    }
    const auto callback = exit_callback_;
    Message message;
    message.lane = Lane::Lifecycle;
    message.fn = [callback, exit] { callback(exit); };
    (void)queue.post(std::move(message));
  }

  void join_waiter() noexcept {
    if (waiter_.joinable() && waiter_.get_id() != std::this_thread::get_id()) {
      waiter_.join();
    }
  }

  pid_t process_id_;
  std::unique_ptr<PosixFramedDuplex> duplex_;
  std::function<void(HostClientExit)> exit_callback_;
  std::thread waiter_;
};

class PosixHostServerChannel final : public HostServerChannel {
public:
  PosixHostServerChannel(Queue &queue, int descriptor, std::size_t max_frame,
                         std::size_t outbound_capacity)
      : queue_(queue), descriptor_(descriptor), max_frame_(max_frame),
        outbound_capacity_(outbound_capacity) {}

  ~PosixHostServerChannel() override { close(); }

  void set_callbacks(HostServerChannelCallbacks callbacks) override {
    callbacks_ = std::move(callbacks);
  }

  void start() override {
    if (!duplex_) {
      PosixFramedDuplex::Callbacks duplex_callbacks;
      duplex_callbacks.on_batch = [this](IpcDecodeBatch batch) {
        for (IpcFrame &frame : batch.frames) {
          callbacks_.on_frame(std::move(frame));
        }
        for (const IpcDecodeError &error : batch.errors) {
          callbacks_.on_decode_error(error);
        }
      };
      duplex_callbacks.on_eof = [this] {
        if (callbacks_.on_closed) {
          callbacks_.on_closed();
        }
      };
      duplex_ = std::make_unique<PosixFramedDuplex>(
          queue_, descriptor_, std::move(duplex_callbacks), max_frame_,
          outbound_capacity_, 64u * 1024u);
      descriptor_ = -1; // ownership moved
      duplex_->start();
    }
  }

  IpcEnqueueResult send(IpcFrame frame) override {
    if (!duplex_) {
      return IpcEnqueueResult::Backpressure;
    }
    return duplex_->send(std::move(frame));
  }

  void close() noexcept override { duplex_.reset(); }

private:
  Queue &queue_;
  int descriptor_;
  std::size_t max_frame_;
  std::size_t outbound_capacity_;
  HostServerChannelCallbacks callbacks_;
  std::unique_ptr<PosixFramedDuplex> duplex_;
};

std::map<std::string, std::string>
host_environment(const HostProcessConfig &process,
                 const HostClientConfig &client) {
  static const std::vector<std::string> reserved{
      kHostChannelModeEnv,
      kHostIpcFdEnv,
      kHostParentPidEnv,
      kHostPeerIdEnv,
  };
  std::map<std::string, std::string> selected;
  for (char **entry = environ; entry != nullptr && *entry != nullptr; ++entry) {
    const std::string value(*entry);
    const std::size_t equals = value.find('=');
    if (equals != std::string::npos) {
      selected[value.substr(0, equals)] = value.substr(equals + 1);
    }
  }
  for (const auto &[key, value] : process.env) {
    if (std::find(reserved.begin(), reserved.end(), key) != reserved.end()) {
      throw HostProcessError(
          "host environment overrides a reserved AVUI process field");
    }
    selected[key] = value;
  }
  selected[kHostChannelModeEnv] =
      process.channel == HostChannelMode::SocketpairFd ? "fd" : "stdio";
  selected[kHostIpcFdEnv] = std::to_string(kHostIpcFd);
  selected[kHostParentPidEnv] = std::to_string(::getpid());
  selected[kHostPeerIdEnv] = client.client_id;
  return selected;
}

std::unique_ptr<HostTransport>
spawn_posix_host(Queue &queue, const HostProcessConfig &process,
                 const HostClientConfig &config,
                 HostTransportCallbacks callbacks) {
  const auto environment = host_environment(process, config);
  std::vector<std::string> env_storage;
  env_storage.reserve(environment.size());
  for (const auto &[key, value] : environment) {
    env_storage.push_back(key + "=" + value);
  }
  std::vector<char *> envp;
  envp.reserve(env_storage.size() + 1);
  for (std::string &value : env_storage) {
    envp.push_back(value.data());
  }
  envp.push_back(nullptr);

  std::vector<char *> argv;
  argv.reserve(process.argv.size() + 1);
  for (const std::string &value : process.argv) {
    argv.push_back(const_cast<char *>(value.c_str()));
  }
  argv.push_back(nullptr);

  SocketPair sockets;
  FileActions actions;
  if (process.channel == HostChannelMode::SocketpairFd) {
    // The child keeps stdin/stdout/stderr: in host mode the child owns
    // the terminal under the same single-writer rules (AVUI-RUN-024).
    require_spawn_action(::posix_spawn_file_actions_adddup2(
        actions.get(), sockets.child(), kHostIpcFd));
    require_spawn_action(::posix_spawn_file_actions_addclosefrom_np(
        actions.get(), kHostIpcFd + 1));
  } else {
    // The framed channel rides the child's stdin/stdout (one socket
    // behind both); the child's terminal acquisition is its own
    // explicit decision. No other descriptor crosses the exec.
    require_spawn_action(::posix_spawn_file_actions_adddup2(
        actions.get(), sockets.child(), STDIN_FILENO));
    require_spawn_action(::posix_spawn_file_actions_adddup2(
        actions.get(), sockets.child(), STDOUT_FILENO));
    if (!process.inherit_stderr) {
      require_spawn_action(::posix_spawn_file_actions_addopen(
          actions.get(), STDERR_FILENO, "/dev/null", O_WRONLY, 0));
    }
    require_spawn_action(::posix_spawn_file_actions_addclosefrom_np(
        actions.get(), STDERR_FILENO + 1));
  }
  if (!process.cwd.empty()) {
    require_spawn_action(::posix_spawn_file_actions_addchdir_np(
        actions.get(), process.cwd.c_str()));
  }

  SpawnAttributes attributes;
  require_spawn_action(::posix_spawnattr_setpgroup(attributes.get(), 0));
  require_spawn_action(
      ::posix_spawnattr_setflags(attributes.get(), POSIX_SPAWN_SETPGROUP));

  pid_t process_id = -1;
  const int error =
      ::posix_spawnp(&process_id, process.argv.front().c_str(), actions.get(),
                     attributes.get(), argv.data(), envp.data());
  if (error != 0) {
    throw HostProcessError("host posix_spawnp failed");
  }
  sockets.close_child();
  const int parent_descriptor = sockets.release_parent();
  try {
    return std::make_unique<PosixHostTransport>(
        queue, process_id, parent_descriptor, std::move(callbacks), config,
        process.read_chunk_bytes);
  } catch (...) {
    (void)::close(parent_descriptor);
    (void)::kill(-process_id, SIGKILL);
    (void)::kill(process_id, SIGKILL);
    int status = 0;
    while (::waitpid(process_id, &status, 0) < 0 && errno == EINTR) {
    }
    throw;
  }
}

std::int64_t parse_positive_environment_integer(const char *name) {
  const char *value = ::getenv(name);
  if (value == nullptr || *value == '\0') {
    throw HostProcessError("missing host process environment");
  }
  errno = 0;
  char *end = nullptr;
  const long long selected = std::strtoll(value, &end, 10);
  if (errno != 0 || end == value || *end != '\0' || selected <= 0) {
    throw HostProcessError("invalid host process environment");
  }
  return static_cast<std::int64_t>(selected);
}

} // namespace

void HostProcessConfig::validate() const {
  if (argv.empty() || argv.front().empty()) {
    throw HostProcessError("host process argv is empty");
  }
  if (read_chunk_bytes == 0 || read_chunk_bytes > 64u * 1024u) {
    throw HostProcessError("host read chunk bound is out of domain");
  }
  static const std::vector<std::string> reserved{
      kHostChannelModeEnv,
      kHostIpcFdEnv,
      kHostParentPidEnv,
      kHostPeerIdEnv,
  };
  for (const auto &[key, value] : env) {
    if (std::find(reserved.begin(), reserved.end(), key) != reserved.end()) {
      throw HostProcessError(
          "host environment overrides a reserved AVUI process field");
    }
  }
}

HostSpawner make_posix_host_spawner(Queue &queue, HostProcessConfig process) {
  process.validate();
  return [&queue, process = std::move(process)](
             const HostClientConfig &config, HostTransportCallbacks callbacks) {
    return spawn_posix_host(queue, process, config, std::move(callbacks));
  };
}

std::unique_ptr<HostServerChannel>
host_server_channel_from_environment(Queue &queue, std::size_t max_frame,
                                     std::size_t outbound_capacity) {
  (void)IpcFrameDecoder(max_frame);
  const char *mode = ::getenv(kHostChannelModeEnv);
  int descriptor = -1;
  if (mode != nullptr && std::string_view(mode) == "stdio") {
    descriptor = STDIN_FILENO;
  } else {
    const std::int64_t value =
        parse_positive_environment_integer(kHostIpcFdEnv);
    if (value > 1024) {
      throw HostProcessError("invalid host channel descriptor");
    }
    descriptor = static_cast<int>(value);
  }
  struct stat status{};
  if (::fstat(descriptor, &status) != 0 || !S_ISSOCK(status.st_mode) ||
      ::isatty(descriptor) != 0) {
    // The framed channel is always a socket; a terminal descriptor is
    // never accepted as the channel (no terminal handle crossing).
    throw HostProcessError("invalid host channel descriptor");
  }
#ifdef __linux__
  // Parent-death backstop next to pipe-EOF detection (AVUI-RUN-017).
  const char *parent = ::getenv(kHostParentPidEnv);
  if (parent != nullptr && *parent != '\0') {
    const std::int64_t parent_pid =
        parse_positive_environment_integer(kHostParentPidEnv);
    if (::prctl(PR_SET_PDEATHSIG, SIGKILL) != 0) {
      throw HostProcessError("host parent-death setup failed");
    }
    if (::getppid() != static_cast<pid_t>(parent_pid)) {
      throw HostProcessError("host parent exited during startup");
    }
  }
#endif
  return std::make_unique<PosixHostServerChannel>(queue, descriptor, max_frame,
                                                  outbound_capacity);
}

} // namespace avui::host

#endif
