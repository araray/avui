// Deterministic isolated-View worker supervision — AVUI-RUN-017/020/042.
#pragma once

#include <avui/core/error.hpp>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/runtime/ipc.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/view.hpp>

namespace avui {

struct ViewWorkerExit {
    int exit_code = -1;
    int term_signal = 0;
};

struct ViewWorkerTransportCallbacks {
    std::function<void(IpcFrame)> on_frame;
    std::function<void(IpcDecodeError)> on_decode_error;
    std::function<void(ViewWorkerExit)> on_exit;
};

class ViewWorkerTransport {
public:
    virtual ~ViewWorkerTransport() = default;
    virtual std::int64_t pid() const noexcept = 0;
    virtual IpcEnqueueResult send(IpcFrame frame) = 0;
    virtual void request_terminate() noexcept = 0;
    virtual void force_kill() noexcept = 0;
};

struct ViewWorkerConfig {
    std::string view_id;
    std::string peer_id;
    std::vector<std::string> argv;
    std::string cwd;
    std::map<std::string, std::string> env;
    nlohmann::json view_spec = nlohmann::json::object();
    nlohmann::json config_subset = nlohmann::json::object();
    std::string theme_digest;

    std::int64_t heartbeat_period_ms = 5'000;
    std::uint32_t missed_heartbeat_limit = 2;
    std::int64_t handshake_timeout_ms = 60'000;
    std::int64_t restart_initial_ms = 100;
    std::int64_t restart_max_ms = 30'000;
    std::uint32_t restart_max_attempts = 8;
    std::int64_t shutdown_grace_ms = 3'000;
};

enum class ViewWorkerStatus : std::uint8_t {
    Stopped,
    Starting,
    Running,
    AwaitingExit,
    Backoff,
    Exhausted,
};

const char* to_string(ViewWorkerStatus status) noexcept;

class ViewWorkerSupervisorError : public Error {
public:
  explicit ViewWorkerSupervisorError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.lifecycle_error";
            options.scope = ErrorScope::Property;
            options.remediation = "Perform the operation from a legal lifecycle state.";
            return options;
        }()) {}
};

class ViewWorkerSupervisor {
public:
    // A transport posts these callbacks onto the runtime writer, never
    // invokes them synchronously before the spawner returns, and its
    // destructor joins/invalidates every callback source before returning.
    using Spawner = std::function<std::unique_ptr<ViewWorkerTransport>(
        const ViewWorkerConfig&, ViewWorkerTransportCallbacks)>;
    using FrameObserver =
        std::function<void(std::string_view, const IpcFrame&)>;

    ViewWorkerSupervisor(ViewRegistry& views, Scheduler& scheduler,
                         const Clock& clock, std::string run_id,
                         Spawner spawner);
    ~ViewWorkerSupervisor();

    ViewWorkerSupervisor(const ViewWorkerSupervisor&) = delete;
    ViewWorkerSupervisor& operator=(const ViewWorkerSupervisor&) = delete;

    void add(ViewWorkerConfig config);
    bool contains(std::string_view view_id) const;
    std::size_t size() const noexcept { return entries_.size(); }

    void start(std::string_view view_id);
    void stop(std::string_view view_id, std::string reason);
    void shutdown_all(std::string reason);
    void add_frame_observer(FrameObserver observer);
    std::optional<std::uint64_t>
    view_model_revision(std::string_view view_id,
                        std::string_view component) const;
    bool request_view_model(std::string_view view_id,
                            std::string component,
                            IpcVmRequestReason reason);

    ViewWorkerStatus status(std::string_view view_id) const;
    nlohmann::json inspect() const;

private:
    struct Entry {
        ViewWorkerConfig config;
        ViewWorkerStatus status = ViewWorkerStatus::Stopped;
        std::unique_ptr<ViewWorkerTransport> transport;
        std::uint64_t generation = 0;
        bool handshaken = false;
        bool deliberate_stop = false;
        bool failure_pending = false;
        std::uint64_t next_nonce = 1;
        std::optional<std::uint64_t> pending_nonce;
        std::uint32_t missed_heartbeats = 0;
        std::uint32_t restart_attempts = 0;
        std::int64_t next_restart_ms = -1;
        std::int64_t last_pong_ms = -1;
        std::string last_failure;
        Scheduler::TimerId heartbeat_timer = 0;
        Scheduler::TimerId handshake_timer = 0;
        Scheduler::TimerId restart_timer = 0;
        Scheduler::TimerId terminate_timer = 0;
        Scheduler::TimerId kill_timer = 0;
        Scope* activity_scope = nullptr;
        std::weak_ptr<const void> activity_scope_lifetime;
        Scope::CleanupId activity_cleanup_id = 0;
        Scope* reaping_scope = nullptr;
        std::weak_ptr<const void> reaping_scope_lifetime;
        std::map<std::string, std::uint64_t> view_model_revisions;
        std::set<std::string> synchronized_components;
        std::uint64_t invalid_view_model_payloads = 0;
        std::uint64_t view_model_desyncs = 0;
    };

    Entry& require(std::string_view view_id);
    const Entry& require(std::string_view view_id) const;
    static void validate_config(const ViewWorkerConfig& config);
    void spawn(Entry& entry);
    void handle_frame(std::string view_id, std::uint64_t generation,
                      IpcFrame frame);
    void handle_decode_error(std::string view_id, std::uint64_t generation,
                             IpcDecodeError error);
    void handle_exit(std::string view_id, std::uint64_t generation,
                     ViewWorkerExit exit);
    void handle_hello(Entry& entry, const IpcFrame& frame);
    void handle_ping(Entry& entry, const IpcFrame& frame);
    void handle_pong(Entry& entry, const IpcFrame& frame);
    bool handle_view_model(Entry& entry, const IpcFrame& frame);
    void handle_invalid_view_model(Entry& entry);
    void request_desync(Entry& entry, const std::string& component);
    bool send_vm_request(Entry& entry, const IpcVmRequest& request);
    void arm_handshake_timeout(Entry& entry);
    void arm_heartbeat(Entry& entry);
    void heartbeat_tick(std::string view_id, std::uint64_t generation);
    void fail_connection(Entry& entry, std::string reason);
    void record_failure(Entry& entry, std::string reason);
    void schedule_restart(Entry& entry);
    void restart(std::string view_id, std::uint64_t generation);
    void cancel_timer(Scheduler::TimerId& timer);
    void cancel_live_timers(Entry& entry);
    void cancel_all_timers(Entry& entry);
    Scope* live_activity_scope(Entry& entry) const noexcept;
    Scope* live_reaping_scope(Entry& entry) const noexcept;
    void detach_activity_cleanup(Entry& entry) noexcept;
    void handle_activity_scope_teardown(std::string view_id) noexcept;
    bool send(Entry& entry, IpcFrame frame);
    IpcHandshakeConfig handshake_config(const Entry& entry) const;

    ViewRegistry& views_;
    Scheduler& scheduler_;
    const Clock& clock_;
    std::string run_id_;
    Spawner spawner_;
    Scope reaping_scope_;
    std::map<std::string, Entry> entries_;
    std::vector<FrameObserver> frame_observers_;
    std::shared_ptr<std::uint8_t> callback_lifetime_ =
        std::make_shared<std::uint8_t>(0);
    bool shutting_down_ = false;
};

} // namespace avui
