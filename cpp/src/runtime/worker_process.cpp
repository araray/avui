// POSIX isolated-View process transport — AVUI-RUN-017/018/022/023.
#ifndef _WIN32

#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <avui/runtime/worker_process.hpp>

#include <algorithm>
#include <cerrno>
#include <condition_variable>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <spawn.h>
#include <string_view>
#include <sys/socket.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
#include <utility>
#include <vector>

#ifdef __linux__
#include <sys/prctl.h>
#endif

extern char** environ;

namespace avui {
namespace {

constexpr std::size_t kMaxReadChunk = IpcFrameDecoder::kDefaultMaxFrame;

#ifdef MSG_NOSIGNAL
constexpr int kSendFlags = MSG_NOSIGNAL;
#else
constexpr int kSendFlags = 0;
#endif

class FileActions {
public:
    FileActions() {
        const int error = ::posix_spawn_file_actions_init(&value_);
        if (error != 0) {
            throw ViewWorkerProcessError("worker file actions init failed");
        }
        initialized_ = true;
    }
    ~FileActions() {
        if (initialized_) {
            (void)::posix_spawn_file_actions_destroy(&value_);
        }
    }
    FileActions(const FileActions&) = delete;
    FileActions& operator=(const FileActions&) = delete;
    posix_spawn_file_actions_t* get() noexcept { return &value_; }

private:
    posix_spawn_file_actions_t value_{};
    bool initialized_ = false;
};

class SpawnAttributes {
public:
    SpawnAttributes() {
        const int error = ::posix_spawnattr_init(&value_);
        if (error != 0) {
            throw ViewWorkerProcessError("worker spawn attributes init failed");
        }
        initialized_ = true;
    }
    ~SpawnAttributes() {
        if (initialized_) {
            (void)::posix_spawnattr_destroy(&value_);
        }
    }
    SpawnAttributes(const SpawnAttributes&) = delete;
    SpawnAttributes& operator=(const SpawnAttributes&) = delete;
    posix_spawnattr_t* get() noexcept { return &value_; }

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
            throw ViewWorkerProcessError("worker socketpair creation failed");
        }
#ifndef SOCK_CLOEXEC
        for (const int descriptor : descriptors_) {
            const int flags = ::fcntl(descriptor, F_GETFD);
            if (flags < 0 ||
                ::fcntl(descriptor, F_SETFD, flags | FD_CLOEXEC) != 0) {
                close_parent();
                close_child();
                throw ViewWorkerProcessError(
                    "worker socket close-on-exec setup failed");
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
                throw ViewWorkerProcessError(
                    "worker socket signal suppression failed");
            }
        }
#endif
    }
    ~SocketPair() {
        close_parent();
        close_child();
    }
    SocketPair(const SocketPair&) = delete;
    SocketPair& operator=(const SocketPair&) = delete;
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
        throw ViewWorkerProcessError("worker spawn file action failed");
    }
}

void validate_options(const ViewWorkerProcessOptions& options) {
    (void)IpcFrameDecoder(options.max_frame);
    (void)IpcDeliveryQueue(options.outbound_capacity, options.max_frame);
    if (options.read_chunk_bytes == 0 ||
        options.read_chunk_bytes > std::min(kMaxReadChunk, options.max_frame)) {
        throw ViewWorkerProcessError("invalid worker read chunk bound");
    }
}

std::map<std::string, std::string>
worker_environment(const ViewWorkerConfig& config) {
    static const std::vector<std::string> reserved{
        kViewWorkerIpcFdEnv,
        kViewWorkerParentPidEnv,
        kViewWorkerViewIdEnv,
        kViewWorkerPeerIdEnv,
    };
    std::map<std::string, std::string> selected;
    for (char** entry = environ; entry != nullptr && *entry != nullptr;
         ++entry) {
        const std::string value(*entry);
        const std::size_t equals = value.find('=');
        if (equals != std::string::npos) {
            selected[value.substr(0, equals)] = value.substr(equals + 1);
        }
    }
    for (const auto& [key, value] : config.env) {
        if (std::find(reserved.begin(), reserved.end(), key) !=
            reserved.end()) {
            throw ViewWorkerProcessError(
                "worker environment overrides a reserved AVUI process field");
        }
        selected[key] = value;
    }
    selected[kViewWorkerIpcFdEnv] = std::to_string(kViewWorkerIpcFd);
    selected[kViewWorkerParentPidEnv] = std::to_string(::getpid());
    selected[kViewWorkerViewIdEnv] = config.view_id;
    selected[kViewWorkerPeerIdEnv] = config.peer_id;
    return selected;
}

std::vector<std::string>
environment_storage(const std::map<std::string, std::string>& environment) {
    std::vector<std::string> storage;
    storage.reserve(environment.size());
    for (const auto& [key, value] : environment) {
        storage.push_back(key + "=" + value);
    }
    return storage;
}

class PosixViewWorkerTransport final : public ViewWorkerTransport {
public:
    PosixViewWorkerTransport(Queue& queue, pid_t process_id, int descriptor,
                             ViewWorkerTransportCallbacks callbacks,
                             ViewWorkerProcessOptions options)
        : queue_(queue), process_id_(process_id), descriptor_(descriptor),
          callbacks_(std::move(callbacks)), decoder_(options.max_frame),
          outbound_(options.outbound_capacity, options.max_frame),
          max_frame_(options.max_frame),
          read_chunk_bytes_(options.read_chunk_bytes) {
        try {
            reader_ = std::thread([this] { read_loop(); });
            writer_ = std::thread([this] { write_loop(); });
            waiter_ = std::thread([this] { wait_loop(); });
        } catch (...) {
            force_kill();
            join_threads();
            throw;
        }
    }

    ~PosixViewWorkerTransport() override {
        force_kill();
        join_threads();
        close_descriptor();
    }

    std::int64_t pid() const noexcept override { return process_id_; }

    IpcEnqueueResult send(IpcFrame frame) override {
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

    void request_terminate() noexcept override { signal_group(SIGTERM); }

    void force_kill() noexcept override {
        begin_close();
        signal_group(SIGKILL);
    }

private:
    void signal_group(int selected_signal) noexcept {
        if (::kill(-process_id_, selected_signal) != 0 && errno == ESRCH) {
            (void)::kill(process_id_, selected_signal);
        }
    }

    void begin_close() noexcept {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            if (closing_) {
                return;
            }
            closing_ = true;
            condition_.notify_all();
        }
        if (descriptor_ >= 0) {
            (void)::shutdown(descriptor_, SHUT_RDWR);
        }
    }

    bool post(Message message) {
        const PostResult result = queue_.post(std::move(message));
        if (result == PostResult::Accepted || result == PostResult::Coalesced) {
            return true;
        }
        force_kill();
        return false;
    }

    bool post_batch(IpcDecodeBatch batch) {
        for (const IpcDecodeError& error : batch.errors) {
            Message message;
            const auto callback = callbacks_.on_decode_error;
            message.fn = [callback, error] { callback(error); };
            message.lane = Lane::Provider;
            if (!post(std::move(message))) {
                return false;
            }
        }
        for (IpcFrame& frame : batch.frames) {
            Message message;
            const auto callback = callbacks_.on_frame;
            message.fn = [callback, selected = std::move(frame)]() mutable {
                callback(std::move(selected));
            };
            message.lane = Lane::Provider;
            if (!post(std::move(message))) {
                return false;
            }
        }
        return true;
    }

    void read_loop() noexcept {
        struct Completion {
            PosixViewWorkerTransport* owner;
            ~Completion() { owner->mark_reader_done(); }
        } completion{this};
        try {
            std::vector<char> buffer(read_chunk_bytes_);
            while (true) {
                {
                    std::lock_guard<std::mutex> lock(mutex_);
                    if (closing_) {
                        return;
                    }
                }
                const ssize_t received =
                    ::recv(descriptor_, buffer.data(), buffer.size(), 0);
                if (received < 0 && errno == EINTR) {
                    continue;
                }
                if (received <= 0) {
                    force_kill();
                    return;
                }
                IpcDecodeBatch batch = decoder_.feed(std::string_view(
                    buffer.data(), static_cast<std::size_t>(received)));
                if (!post_batch(std::move(batch)) || decoder_.fatal()) {
                    return;
                }
            }
        } catch (...) {
            force_kill();
        }
    }

    void mark_reader_done() noexcept {
        std::lock_guard<std::mutex> lock(mutex_);
        reader_done_ = true;
        condition_.notify_all();
    }

    void write_loop() noexcept {
        try {
            while (true) {
                std::optional<IpcQueuedFrame> queued;
                {
                    std::unique_lock<std::mutex> lock(mutex_);
                    condition_.wait(lock, [this] {
                        return closing_ || process_done_ ||
                               outbound_.size() != 0;
                    });
                    if (closing_ || process_done_) {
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
                    const ssize_t written =
                        ::send(descriptor_, encoded.data() + offset,
                               encoded.size() - offset, kSendFlags);
                    if (written < 0 && errno == EINTR) {
                        continue;
                    }
                    if (written <= 0) {
                        force_kill();
                        return;
                    }
                    offset += static_cast<std::size_t>(written);
                }
            }
        } catch (...) {
            force_kill();
        }
    }

    void wait_loop() noexcept {
        int status = 0;
        pid_t waited = -1;
        do {
            waited = ::waitpid(process_id_, &status, 0);
        } while (waited < 0 && errno == EINTR);
        // Kill any descendants still holding the inherited socket, then let
        // the reader drain every kernel-buffered frame before exit delivery.
        signal_group(SIGKILL);
        {
            std::unique_lock<std::mutex> lock(mutex_);
            process_done_ = true;
            condition_.notify_all();
            condition_.wait(lock, [this] { return reader_done_; });
        }
        begin_close();
        ViewWorkerExit exit;
        if (waited == process_id_) {
            if (WIFEXITED(status)) {
                exit.exit_code = WEXITSTATUS(status);
            } else if (WIFSIGNALED(status)) {
                exit.term_signal = WTERMSIG(status);
            }
        }
        Message message;
        const auto callback = callbacks_.on_exit;
        message.fn = [callback, exit] { callback(exit); };
        message.lane = Lane::Provider;
        (void)post(std::move(message));
    }

    void join_threads() noexcept {
        const std::thread::id current = std::this_thread::get_id();
        for (std::thread* thread : {&reader_, &writer_, &waiter_}) {
            if (thread->joinable() && thread->get_id() != current) {
                thread->join();
            }
        }
    }

    void close_descriptor() noexcept {
        if (descriptor_ >= 0) {
            (void)::close(descriptor_);
            descriptor_ = -1;
        }
    }

    Queue& queue_;
    pid_t process_id_;
    int descriptor_;
    ViewWorkerTransportCallbacks callbacks_;
    IpcFrameDecoder decoder_;
    IpcDeliveryQueue outbound_;
    std::size_t max_frame_;
    std::size_t read_chunk_bytes_;
    std::mutex mutex_;
    std::condition_variable condition_;
    bool closing_ = false;
    bool process_done_ = false;
    bool reader_done_ = false;
    std::thread reader_;
    std::thread writer_;
    std::thread waiter_;
};

std::unique_ptr<ViewWorkerTransport>
spawn_posix_worker(Queue& queue, const ViewWorkerProcessOptions& options,
                   const ViewWorkerConfig& config,
                   ViewWorkerTransportCallbacks callbacks) {
    const auto environment = worker_environment(config);
    auto env_storage = environment_storage(environment);
    std::vector<char*> envp;
    envp.reserve(env_storage.size() + 1);
    for (std::string& value : env_storage) {
        envp.push_back(value.data());
    }
    envp.push_back(nullptr);

    std::vector<char*> argv;
    argv.reserve(config.argv.size() + 1);
    for (const std::string& value : config.argv) {
        argv.push_back(const_cast<char*>(value.c_str()));
    }
    argv.push_back(nullptr);

    SocketPair sockets;
    FileActions actions;
    require_spawn_action(::posix_spawn_file_actions_addopen(
        actions.get(), STDIN_FILENO, "/dev/null", O_RDONLY, 0));
    require_spawn_action(::posix_spawn_file_actions_addopen(
        actions.get(), STDOUT_FILENO, "/dev/null", O_WRONLY, 0));
    require_spawn_action(::posix_spawn_file_actions_addopen(
        actions.get(), STDERR_FILENO, "/dev/null", O_WRONLY, 0));
    require_spawn_action(::posix_spawn_file_actions_adddup2(
        actions.get(), sockets.child(), kViewWorkerIpcFd));
    require_spawn_action(::posix_spawn_file_actions_addclosefrom_np(
        actions.get(), kViewWorkerIpcFd + 1));
    if (!config.cwd.empty()) {
        require_spawn_action(::posix_spawn_file_actions_addchdir_np(
            actions.get(), config.cwd.c_str()));
    }

    SpawnAttributes attributes;
    require_spawn_action(::posix_spawnattr_setpgroup(attributes.get(), 0));
    require_spawn_action(
        ::posix_spawnattr_setflags(attributes.get(), POSIX_SPAWN_SETPGROUP));

    pid_t process_id = -1;
    const int error =
        ::posix_spawnp(&process_id, config.argv.front().c_str(), actions.get(),
                       attributes.get(), argv.data(), envp.data());
    if (error != 0) {
        throw ViewWorkerProcessError("worker posix_spawnp failed");
    }
    sockets.close_child();
    const int parent_descriptor = sockets.release_parent();
    try {
        return std::make_unique<PosixViewWorkerTransport>(
            queue, process_id, parent_descriptor, std::move(callbacks),
            options);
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

std::int64_t parse_positive_environment_integer(const char* name) {
    const char* value = ::getenv(name);
    if (value == nullptr || *value == '\0') {
        throw ViewWorkerProcessError("missing worker process environment");
    }
    errno = 0;
    char* end = nullptr;
    const long long selected = std::strtoll(value, &end, 10);
    if (errno != 0 || end == value || *end != '\0' || selected <= 0) {
        throw ViewWorkerProcessError("invalid worker process environment");
    }
    return static_cast<std::int64_t>(selected);
}

std::string require_environment_text(const char* name) {
    const char* value = ::getenv(name);
    if (value == nullptr || *value == '\0') {
        throw ViewWorkerProcessError("missing worker process environment");
    }
    return value;
}

} // namespace

ViewWorkerSupervisor::Spawner
make_posix_view_worker_spawner(Queue& queue, ViewWorkerProcessOptions options) {
    validate_options(options);
    return [&queue, options](const ViewWorkerConfig& config,
                             ViewWorkerTransportCallbacks callbacks) {
        return spawn_posix_worker(queue, options, config, std::move(callbacks));
    };
}

ViewWorkerChildConnection::ViewWorkerChildConnection(int descriptor,
                                                     std::int64_t parent_pid,
                                                     std::string view_id,
                                                     std::string peer_id,
                                                     std::size_t max_frame)
    : descriptor_(descriptor), parent_pid_(parent_pid),
      view_id_(std::move(view_id)), peer_id_(std::move(peer_id)),
      max_frame_(max_frame), decoder_(max_frame) {}

ViewWorkerChildConnection
ViewWorkerChildConnection::from_environment(std::size_t max_frame) {
    (void)IpcFrameDecoder(max_frame);
    const std::int64_t descriptor_value =
        parse_positive_environment_integer(kViewWorkerIpcFdEnv);
    const std::int64_t parent_pid =
        parse_positive_environment_integer(kViewWorkerParentPidEnv);
    if (descriptor_value > std::numeric_limits<int>::max()) {
        throw ViewWorkerProcessError("invalid worker process descriptor");
    }
    const int descriptor = static_cast<int>(descriptor_value);
    if (::fcntl(descriptor, F_GETFD) < 0 || ::isatty(descriptor) != 0) {
        throw ViewWorkerProcessError("invalid worker process channel");
    }
#ifdef __linux__
    if (::prctl(PR_SET_PDEATHSIG, SIGKILL) != 0) {
        throw ViewWorkerProcessError("worker parent-death setup failed");
    }
    if (::getppid() != static_cast<pid_t>(parent_pid)) {
        throw ViewWorkerProcessError("worker parent exited during startup");
    }
#endif
    return ViewWorkerChildConnection(
        descriptor, parent_pid, require_environment_text(kViewWorkerViewIdEnv),
        require_environment_text(kViewWorkerPeerIdEnv), max_frame);
}

ViewWorkerChildConnection::~ViewWorkerChildConnection() { close(); }

ViewWorkerChildConnection::ViewWorkerChildConnection(
    ViewWorkerChildConnection&& other) noexcept
    : descriptor_(other.descriptor_), parent_pid_(other.parent_pid_),
      view_id_(std::move(other.view_id_)), peer_id_(std::move(other.peer_id_)),
      max_frame_(other.max_frame_), decoder_(std::move(other.decoder_)) {
    other.descriptor_ = -1;
}

ViewWorkerChildConnection& ViewWorkerChildConnection::operator=(
    ViewWorkerChildConnection&& other) noexcept {
    if (this != &other) {
        close();
        descriptor_ = other.descriptor_;
        parent_pid_ = other.parent_pid_;
        view_id_ = std::move(other.view_id_);
        peer_id_ = std::move(other.peer_id_);
        max_frame_ = other.max_frame_;
        decoder_ = std::move(other.decoder_);
        other.descriptor_ = -1;
    }
    return *this;
}

void ViewWorkerChildConnection::send(IpcFrame frame) {
    if (closed()) {
        throw ViewWorkerProcessError("worker process channel is closed");
    }
    const std::vector<std::uint8_t> encoded =
        encode_ipc_frame(frame, max_frame_);
    std::size_t offset = 0;
    while (offset < encoded.size()) {
        const ssize_t written = ::send(descriptor_, encoded.data() + offset,
                                       encoded.size() - offset, kSendFlags);
        if (written < 0 && errno == EINTR) {
            continue;
        }
        if (written <= 0) {
            throw ViewWorkerProcessError("worker process channel write failed");
        }
        offset += static_cast<std::size_t>(written);
    }
}

std::optional<IpcDecodeBatch> ViewWorkerChildConnection::receive() {
    if (closed()) {
        return std::nullopt;
    }
    std::vector<char> buffer(64u * 1024u);
    while (true) {
        const ssize_t received =
            ::recv(descriptor_, buffer.data(), buffer.size(), 0);
        if (received < 0 && errno == EINTR) {
            continue;
        }
        if (received == 0) {
            close();
            return std::nullopt;
        }
        if (received < 0) {
            throw ViewWorkerProcessError("worker process channel read failed");
        }
        IpcDecodeBatch batch = decoder_.feed(std::string_view(
            buffer.data(), static_cast<std::size_t>(received)));
        if (!batch.frames.empty() || !batch.errors.empty()) {
            return batch;
        }
    }
}

void ViewWorkerChildConnection::close() noexcept {
    if (descriptor_ >= 0) {
        (void)::close(descriptor_);
        descriptor_ = -1;
    }
}

} // namespace avui

#endif
