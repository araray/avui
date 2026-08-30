#include <avui/runtime/worker_supervisor.hpp>

#include <algorithm>
#include <limits>
#include <set>
#include <utility>

namespace avui {
namespace {

constexpr std::int64_t kMaxDurationMs = 86'400'000;

std::uint64_t require_nonce(const IpcFrame& frame, const char* schema) {
    if (frame.compressed()) {
        throw ViewWorkerSupervisorError(
            "heartbeat frames must not be compressed");
    }
    const nlohmann::json payload = decode_ipc_json(frame.payload);
    if (payload.size() != 3 || payload["$schema"] != schema ||
        !payload.contains("nonce") ||
        !payload["nonce"].is_number_unsigned() ||
        !payload.contains("ts_ms") ||
        !payload["ts_ms"].is_number_integer()) {
        throw ViewWorkerSupervisorError("invalid heartbeat payload");
    }
    for (const auto& [key, value] : payload.items()) {
        (void)value;
        if (key != "$schema" && key != "nonce" && key != "ts_ms") {
            throw ViewWorkerSupervisorError("invalid heartbeat payload");
        }
    }
    return payload["nonce"].get<std::uint64_t>();
}

IpcFrame heartbeat_frame(IpcMessageType type, std::uint64_t nonce,
                         std::int64_t now_ms) {
    const char* schema = type == IpcMessageType::Ping
                             ? "avui.ipc.ping/v1"
                             : "avui.ipc.pong/v1";
    return {0,
            type,
            encode_ipc_json({{"$schema", schema},
                             {"nonce", nonce},
                             {"ts_ms", now_ms}})};
}

IpcFrame shutdown_frame(std::string_view reason) {
    return {0,
            IpcMessageType::Control,
            encode_ipc_json({{"$schema", "avui.ipc.control/v1"},
                             {"operation", "shutdown"},
                             {"reason", std::string(reason)}})};
}

bool bounded_text(std::string_view value, std::size_t max_bytes,
                  bool allow_empty = false) {
    return (allow_empty || !value.empty()) && value.size() <= max_bytes &&
           value.find('\0') == std::string_view::npos;
}

} // namespace

const char* to_string(ViewWorkerStatus status) noexcept {
    switch (status) {
    case ViewWorkerStatus::Stopped: return "stopped";
    case ViewWorkerStatus::Starting: return "starting";
    case ViewWorkerStatus::Running: return "running";
    case ViewWorkerStatus::AwaitingExit: return "awaiting-exit";
    case ViewWorkerStatus::Backoff: return "backoff";
    case ViewWorkerStatus::Exhausted: return "exhausted";
    }
    return "unknown";
}

ViewWorkerSupervisor::ViewWorkerSupervisor(
    ViewRegistry& views, Scheduler& scheduler, const Clock& clock,
    std::string run_id, Spawner spawner)
    : views_(views), scheduler_(scheduler), clock_(clock),
      run_id_(std::move(run_id)), spawner_(std::move(spawner)),
      reaping_scope_(ScopeKind::Application,
                     "worker-supervisor:" + run_id_) {
    if (views_.mode() != ViewLifecycleMode::IsolationWarmth) {
        throw ViewWorkerSupervisorError(
            "View worker supervision requires isolation/warmth View mode");
    }
    if (!bounded_text(run_id_, 256) || !spawner_) {
        throw ViewWorkerSupervisorError(
            "View worker supervisor requires a run ID and spawner");
    }
}

ViewWorkerSupervisor::~ViewWorkerSupervisor() {
    shutting_down_ = true;
    callback_lifetime_.reset();
    for (auto& [id, entry] : entries_) {
        (void)id;
        detach_activity_cleanup(entry);
        cancel_all_timers(entry);
        if (entry.transport) {
            entry.transport->force_kill();
            entry.transport.reset();
        }
    }
    try {
        reaping_scope_.teardown();
    } catch (...) {
        // All supervisor-owned timers and transports are already closed.
    }
}

void ViewWorkerSupervisor::validate_config(const ViewWorkerConfig& config) {
    if (!bounded_text(config.view_id, 256) ||
        !bounded_text(config.peer_id, 256) || config.argv.empty() ||
        config.argv.size() > 256 ||
        !bounded_text(config.theme_digest, 512)) {
        throw ViewWorkerSupervisorError("invalid View worker configuration");
    }
    for (const std::string& argument : config.argv) {
        if (!bounded_text(argument, 64 * 1024)) {
            throw ViewWorkerSupervisorError(
                "View worker argv contains an invalid argument");
        }
    }
    if (!bounded_text(config.cwd, 4096, true) || config.env.size() > 1024) {
        throw ViewWorkerSupervisorError(
            "View worker cwd or environment exceeds its bound");
    }
    for (const auto& [key, value] : config.env) {
        if (!bounded_text(key, 1024) || key.find('=') != std::string::npos ||
            !bounded_text(value, 64 * 1024, true)) {
            throw ViewWorkerSupervisorError(
                "View worker environment contains an invalid entry");
        }
    }
    if (!config.view_spec.is_object() ||
        !config.config_subset.is_object()) {
        throw ViewWorkerSupervisorError(
            "View worker handshake context must contain JSON objects");
    }
    (void)encode_ipc_json(
        {{"$schema", "avui.ipc.worker-context/v1"},
         {"view_spec", config.view_spec},
         {"config_subset", config.config_subset}});
    const auto valid_duration = [](std::int64_t value) {
        return value > 0 && value <= kMaxDurationMs;
    };
    if (!valid_duration(config.heartbeat_period_ms) ||
        config.missed_heartbeat_limit == 0 ||
        config.missed_heartbeat_limit > 64 ||
        !valid_duration(config.handshake_timeout_ms) ||
        !valid_duration(config.restart_initial_ms) ||
        !valid_duration(config.restart_max_ms) ||
        config.restart_initial_ms > config.restart_max_ms ||
        config.restart_max_attempts > 64 ||
        !valid_duration(config.shutdown_grace_ms)) {
        throw ViewWorkerSupervisorError(
            "View worker timing or restart bounds are invalid");
    }
}

void ViewWorkerSupervisor::add(ViewWorkerConfig config) {
    validate_config(config);
    if (!views_.contains(config.view_id)) {
        throw ViewWorkerSupervisorError(
            "View worker requires an existing View registry entry");
    }
    if (entries_.find(config.view_id) != entries_.end()) {
        throw ViewWorkerSupervisorError("duplicate supervised View worker");
    }
    Scope& activity_scope = views_.lifecycle_scope(config.view_id);
    if (activity_scope.cancel_requested() || activity_scope.torn_down()) {
        throw ViewWorkerSupervisorError(
            "View worker requires a live View lifecycle scope");
    }
    Entry entry;
    entry.config = std::move(config);
    const std::string id = entry.config.view_id;
    entry.activity_scope = &activity_scope;
    entry.activity_scope_lifetime = activity_scope.lifetime();
    entry.reaping_scope = &reaping_scope_.create_child(
        ScopeKind::Command, "worker-reaping:" + id);
    entry.reaping_scope_lifetime = entry.reaping_scope->lifetime();
    auto [inserted, ok] = entries_.emplace(id, std::move(entry));
    (void)ok;
    const std::weak_ptr<std::uint8_t> lifetime = callback_lifetime_;
    try {
        inserted->second.activity_cleanup_id = activity_scope.on_cleanup(
            [this, id, lifetime] {
                if (!lifetime.expired()) {
                    handle_activity_scope_teardown(id);
                }
            });
    } catch (...) {
        entries_.erase(inserted);
        throw;
    }
}

bool ViewWorkerSupervisor::contains(std::string_view view_id) const {
    return entries_.find(std::string(view_id)) != entries_.end();
}

ViewWorkerSupervisor::Entry&
ViewWorkerSupervisor::require(std::string_view view_id) {
    const auto found = entries_.find(std::string(view_id));
    if (found == entries_.end()) {
        throw ViewWorkerSupervisorError("unknown supervised View worker");
    }
    return found->second;
}

const ViewWorkerSupervisor::Entry&
ViewWorkerSupervisor::require(std::string_view view_id) const {
    const auto found = entries_.find(std::string(view_id));
    if (found == entries_.end()) {
        throw ViewWorkerSupervisorError("unknown supervised View worker");
    }
    return found->second;
}

void ViewWorkerSupervisor::start(std::string_view view_id) {
    Entry& entry = require(view_id);
    if (shutting_down_ || live_activity_scope(entry) == nullptr) {
        return;
    }
    if (entry.status != ViewWorkerStatus::Stopped &&
        entry.status != ViewWorkerStatus::Backoff &&
        entry.status != ViewWorkerStatus::Exhausted) {
        return;
    }
    if (entry.status == ViewWorkerStatus::Exhausted) {
        entry.restart_attempts = 0;
    }
    cancel_timer(entry.restart_timer);
    entry.deliberate_stop = false;
    spawn(entry);
}

void ViewWorkerSupervisor::spawn(Entry& entry) {
    if (live_activity_scope(entry) == nullptr) {
        entry.status = ViewWorkerStatus::Stopped;
        return;
    }
    cancel_live_timers(entry);
    entry.transport.reset();
    entry.status = ViewWorkerStatus::Starting;
    entry.handshaken = false;
    entry.failure_pending = false;
    entry.pending_nonce.reset();
    entry.missed_heartbeats = 0;
    entry.last_pong_ms = -1;
    entry.next_restart_ms = -1;
    ++entry.generation;
    entry.synchronized_components.clear();
    if (views_.state(entry.config.view_id) != ViewState::WIP) {
        views_.begin_wip(entry.config.view_id, "worker handshake");
    }
    const std::uint64_t generation = entry.generation;
    const std::string view_id = entry.config.view_id;
    const std::weak_ptr<std::uint8_t> lifetime = callback_lifetime_;
    ViewWorkerTransportCallbacks callbacks;
    callbacks.on_frame = [this, view_id, generation,
                          lifetime](IpcFrame frame) {
        if (lifetime.expired()) {
            return;
        }
        handle_frame(view_id, generation, std::move(frame));
    };
    callbacks.on_decode_error =
        [this, view_id, generation, lifetime](IpcDecodeError error) {
            if (lifetime.expired()) {
                return;
            }
            handle_decode_error(view_id, generation, error);
        };
    callbacks.on_exit = [this, view_id, generation,
                         lifetime](ViewWorkerExit exit) {
        if (lifetime.expired()) {
            return;
        }
        handle_exit(view_id, generation, exit);
    };
    try {
        entry.transport = spawner_(entry.config, std::move(callbacks));
    } catch (...) {
        entry.transport.reset();
    }
    if (!entry.transport) {
        record_failure(entry, "worker spawn failed");
        return;
    }
    arm_handshake_timeout(entry);
}

IpcHandshakeConfig
ViewWorkerSupervisor::handshake_config(const Entry& entry) const {
    IpcHandshakeConfig config;
    config.protocol = {1, 0};
    config.capabilities = {"heartbeat"};
    config.capability_min_minor = {{"heartbeat", 0}};
    config.run_id = run_id_;
    config.view_spec = entry.config.view_spec;
    config.config_subset = entry.config.config_subset;
    config.theme_digest = entry.config.theme_digest;
    return config;
}

void ViewWorkerSupervisor::handle_frame(std::string view_id,
                                        std::uint64_t generation,
                                        IpcFrame frame) {
    auto found = entries_.find(view_id);
    if (found == entries_.end() || found->second.generation != generation ||
        !found->second.transport) {
        return;
    }
    Entry& entry = found->second;
    try {
        if (!entry.handshaken) {
            if (frame.type != IpcMessageType::Hello) {
                fail_connection(entry, "worker sent traffic before HELLO");
                return;
            }
            handle_hello(entry, frame);
            return;
        }
        if (frame.type == IpcMessageType::Ping) {
            handle_ping(entry, frame);
            return;
        }
        if (frame.type == IpcMessageType::Pong) {
            handle_pong(entry, frame);
            return;
        }
        if ((frame.type == IpcMessageType::VmFull ||
             frame.type == IpcMessageType::VmDelta) &&
            !handle_view_model(entry, frame)) {
            return;
        }
        if (frame.type == IpcMessageType::VmRequest) {
            handle_invalid_view_model(entry);
            return;
        }
        const auto observers = frame_observers_;
        for (const auto& observer : observers) {
            try {
                observer(view_id, frame);
            } catch (...) {
                // User observers never control worker liveness.
            }
        }
    } catch (const std::exception&) {
        fail_connection(entry, "worker sent an invalid IPC payload");
    }
}

void ViewWorkerSupervisor::handle_hello(Entry& entry,
                                        const IpcFrame& frame) {
    if (frame.compressed()) {
        throw ViewWorkerSupervisorError("HELLO must not be compressed");
    }
    const IpcHello hello = ipc_hello_from_json(decode_ipc_json(frame.payload));
    if (hello.role != IpcPeerRole::ViewWorker ||
        hello.peer_id != entry.config.peer_id || !entry.transport ||
        hello.pid != entry.transport->pid()) {
        throw ViewWorkerSupervisorError("worker HELLO identity mismatch");
    }
    const IpcWelcome welcome =
        negotiate_ipc_hello(hello, handshake_config(entry));
    if (!send(entry, {0, IpcMessageType::Welcome,
                      encode_ipc_json(ipc_welcome_to_json(welcome))})) {
        return;
    }
    cancel_timer(entry.handshake_timer);
    entry.handshaken = true;
    entry.status = ViewWorkerStatus::Running;
    entry.last_pong_ms = clock_.now_ms();
    views_.complete_wip(entry.config.view_id, "worker ready");
    for (const auto& [component, revision] : entry.view_model_revisions) {
        (void)revision;
        if (!send_vm_request(
                entry, {entry.config.view_id, component,
                        IpcVmRequestReason::Revive})) {
            return;
        }
    }
    arm_heartbeat(entry);
}

void ViewWorkerSupervisor::handle_ping(Entry& entry,
                                       const IpcFrame& frame) {
    const std::uint64_t nonce =
        require_nonce(frame, "avui.ipc.ping/v1");
    (void)send(entry, heartbeat_frame(IpcMessageType::Pong, nonce,
                                      clock_.now_ms()));
}

void ViewWorkerSupervisor::handle_pong(Entry& entry,
                                       const IpcFrame& frame) {
    const std::uint64_t nonce =
        require_nonce(frame, "avui.ipc.pong/v1");
    if (!entry.pending_nonce.has_value()) {
        return;
    }
    if (nonce > *entry.pending_nonce) {
        throw ViewWorkerSupervisorError("worker PONG nonce mismatch");
    }
    entry.missed_heartbeats = 0;
    entry.last_pong_ms = clock_.now_ms();
    if (nonce == *entry.pending_nonce) {
        entry.pending_nonce.reset();
        entry.restart_attempts = 0;
        entry.next_restart_ms = -1;
    }
}

bool ViewWorkerSupervisor::send_vm_request(
    Entry& entry, const IpcVmRequest& request) {
    return send(entry, {0, IpcMessageType::VmRequest,
                        encode_ipc_json(ipc_vm_request_to_json(request))});
}

void ViewWorkerSupervisor::handle_invalid_view_model(Entry& entry) {
    ++entry.invalid_view_model_payloads;
    (void)send(entry, make_ipc_error_frame(
                          {IpcErrorCode::InvalidPayload, false}));
}

void ViewWorkerSupervisor::request_desync(Entry& entry,
                                          const std::string& component) {
    ++entry.view_model_desyncs;
    entry.synchronized_components.erase(component);
    (void)send_vm_request(entry, {entry.config.view_id, component,
                                  IpcVmRequestReason::Desync});
}

bool ViewWorkerSupervisor::handle_view_model(Entry& entry,
                                             const IpcFrame& frame) {
    if (frame.compressed()) {
        handle_invalid_view_model(entry);
        return false;
    }
    try {
        const nlohmann::json payload = decode_ipc_json(frame.payload);
        if (frame.type == IpcMessageType::VmFull) {
            const IpcVmFull full = ipc_vm_full_from_json(payload);
            if (full.view_id != entry.config.view_id) {
                handle_invalid_view_model(entry);
                return false;
            }
            const auto current =
                entry.view_model_revisions.find(full.component);
            if (entry.synchronized_components.count(full.component) != 0 &&
                current != entry.view_model_revisions.end() &&
                full.revision < current->second) {
                request_desync(entry, full.component);
                return false;
            }
            entry.view_model_revisions[full.component] = full.revision;
            entry.synchronized_components.insert(full.component);
            return true;
        }
        const IpcVmDelta delta = ipc_vm_delta_from_json(payload);
        if (delta.view_id != entry.config.view_id) {
            handle_invalid_view_model(entry);
            return false;
        }
        const auto current =
            entry.view_model_revisions.find(delta.component);
        if (entry.synchronized_components.count(delta.component) == 0 ||
            current == entry.view_model_revisions.end() ||
            current->second != delta.base_revision) {
            request_desync(entry, delta.component);
            return false;
        }
        current->second = delta.revision();
        return true;
    } catch (const IpcCodecError&) {
        handle_invalid_view_model(entry);
        return false;
    }
}

void ViewWorkerSupervisor::handle_decode_error(
    std::string view_id, std::uint64_t generation, IpcDecodeError error) {
    auto found = entries_.find(view_id);
    if (found == entries_.end() || found->second.generation != generation ||
        !found->second.transport) {
        return;
    }
    Entry& entry = found->second;
    if (!error.fatal) {
        (void)send(entry, make_ipc_error_frame(error));
        return;
    }
    fail_connection(entry, "worker transport framing failed");
}

void ViewWorkerSupervisor::handle_exit(std::string view_id,
                                       std::uint64_t generation,
                                       ViewWorkerExit exit) {
    auto found = entries_.find(view_id);
    if (found == entries_.end() || found->second.generation != generation) {
        return;
    }
    Entry& entry = found->second;
    cancel_live_timers(entry);
    cancel_timer(entry.terminate_timer);
    cancel_timer(entry.kill_timer);
    entry.transport.reset();
    entry.synchronized_components.clear();
    if (entry.deliberate_stop || shutting_down_) {
        entry.status = ViewWorkerStatus::Stopped;
        entry.failure_pending = false;
        return;
    }
    const std::string reason =
        entry.failure_pending
            ? entry.last_failure
            : (exit.term_signal != 0
                   ? "worker exited by signal"
                   : "worker exited unexpectedly");
    record_failure(entry, reason);
}

void ViewWorkerSupervisor::arm_handshake_timeout(Entry& entry) {
    const std::string id = entry.config.view_id;
    const std::uint64_t generation = entry.generation;
    entry.handshake_timer = scheduler_.call_later(
        entry.config.handshake_timeout_ms, [this, id, generation] {
            auto found = entries_.find(id);
            if (found != entries_.end() &&
                found->second.generation == generation &&
                !found->second.handshaken) {
                found->second.handshake_timer = 0;
                fail_connection(found->second, "worker HELLO timed out");
            }
        }, live_activity_scope(entry));
}

void ViewWorkerSupervisor::arm_heartbeat(Entry& entry) {
    const std::string id = entry.config.view_id;
    const std::uint64_t generation = entry.generation;
    entry.heartbeat_timer = scheduler_.call_later(
        entry.config.heartbeat_period_ms,
        [this, id, generation] { heartbeat_tick(id, generation); },
        live_activity_scope(entry));
}

void ViewWorkerSupervisor::heartbeat_tick(std::string view_id,
                                          std::uint64_t generation) {
    auto found = entries_.find(view_id);
    if (found == entries_.end() || found->second.generation != generation) {
        return;
    }
    Entry& entry = found->second;
    entry.heartbeat_timer = 0;
    if (!entry.transport || !entry.handshaken ||
        entry.status != ViewWorkerStatus::Running) {
        return;
    }
    if (entry.pending_nonce.has_value()) {
        ++entry.missed_heartbeats;
        if (entry.missed_heartbeats >=
            entry.config.missed_heartbeat_limit) {
            fail_connection(entry, "worker missed heartbeat limit");
            return;
        }
    }
    const std::uint64_t nonce = entry.next_nonce++;
    entry.pending_nonce = nonce;
    if (!send(entry, heartbeat_frame(IpcMessageType::Ping, nonce,
                                     clock_.now_ms()))) {
        return;
    }
    arm_heartbeat(entry);
}

bool ViewWorkerSupervisor::send(Entry& entry, IpcFrame frame) {
    if (!entry.transport) {
        return false;
    }
    IpcEnqueueResult result;
    try {
        result = entry.transport->send(std::move(frame));
    } catch (...) {
        fail_connection(entry, "worker outbound transport failed");
        return false;
    }
    if (result == IpcEnqueueResult::Backpressure) {
        fail_connection(entry, "worker outbound queue saturated");
        return false;
    }
    return true;
}

void ViewWorkerSupervisor::fail_connection(Entry& entry,
                                           std::string reason) {
    if (!entry.transport || entry.failure_pending) {
        return;
    }
    entry.failure_pending = true;
    entry.last_failure = std::move(reason);
    entry.status = ViewWorkerStatus::AwaitingExit;
    cancel_live_timers(entry);
    entry.transport->force_kill();
    const std::string id = entry.config.view_id;
    const std::uint64_t generation = entry.generation;
    Scope* reaping_scope = live_reaping_scope(entry);
    if (reaping_scope == nullptr) {
        handle_exit(id, generation, {-1, 9});
        return;
    }
    entry.kill_timer = scheduler_.call_later(
        entry.config.shutdown_grace_ms, [this, id, generation] {
            auto found = entries_.find(id);
            if (found != entries_.end() &&
                found->second.generation == generation &&
                found->second.transport &&
                found->second.failure_pending) {
                found->second.kill_timer = 0;
                handle_exit(id, generation, {-1, 9});
            }
        }, reaping_scope);
}

void ViewWorkerSupervisor::record_failure(Entry& entry,
                                          std::string reason) {
    cancel_live_timers(entry);
    entry.handshaken = false;
    entry.failure_pending = false;
    entry.pending_nonce.reset();
    entry.synchronized_components.clear();
    entry.last_failure = std::move(reason);
    if (views_.contains(entry.config.view_id) &&
        views_.state(entry.config.view_id) != ViewState::TERMINATED) {
        views_.mark_worker_died(entry.config.view_id, entry.last_failure);
    }
    schedule_restart(entry);
}

void ViewWorkerSupervisor::schedule_restart(Entry& entry) {
    if (shutting_down_ || entry.deliberate_stop ||
        entry.restart_attempts >= entry.config.restart_max_attempts ||
        live_activity_scope(entry) == nullptr) {
        entry.status = ViewWorkerStatus::Exhausted;
        entry.next_restart_ms = -1;
        return;
    }
    std::int64_t delay = entry.config.restart_initial_ms;
    for (std::uint32_t attempt = 0; attempt < entry.restart_attempts;
         ++attempt) {
        if (delay >= entry.config.restart_max_ms / 2) {
            delay = entry.config.restart_max_ms;
            break;
        }
        delay *= 2;
    }
    delay = std::min(delay, entry.config.restart_max_ms);
    ++entry.restart_attempts;
    entry.status = ViewWorkerStatus::Backoff;
    entry.next_restart_ms = clock_.now_ms() + delay;
    const std::string id = entry.config.view_id;
    const std::uint64_t generation = entry.generation;
    entry.restart_timer = scheduler_.call_later(
        delay, [this, id, generation] { restart(id, generation); },
        live_activity_scope(entry));
}

void ViewWorkerSupervisor::restart(std::string view_id,
                                   std::uint64_t generation) {
    auto found = entries_.find(view_id);
    if (found == entries_.end() || found->second.generation != generation) {
        return;
    }
    Entry& entry = found->second;
    entry.restart_timer = 0;
    if (entry.status != ViewWorkerStatus::Backoff || entry.deliberate_stop ||
        shutting_down_) {
        return;
    }
    spawn(entry);
}

void ViewWorkerSupervisor::stop(std::string_view view_id,
                                std::string reason) {
    Entry& entry = require(view_id);
    if (entry.deliberate_stop &&
        entry.status == ViewWorkerStatus::AwaitingExit) {
        return;
    }
    entry.deliberate_stop = true;
    entry.next_restart_ms = -1;
    cancel_timer(entry.restart_timer);
    cancel_live_timers(entry);
    if (!entry.transport) {
        entry.status = ViewWorkerStatus::Stopped;
        return;
    }
    entry.status = ViewWorkerStatus::AwaitingExit;
    try {
        (void)entry.transport->send(shutdown_frame(reason));
    } catch (...) {
        // Continue with the mandatory terminate/kill shutdown sequence.
    }
    const std::string id = entry.config.view_id;
    const std::uint64_t generation = entry.generation;
    Scope* reaping_scope = live_reaping_scope(entry);
    if (reaping_scope == nullptr) {
        entry.transport->force_kill();
        handle_exit(id, generation, {-1, 9});
        return;
    }
    entry.terminate_timer = scheduler_.call_later(
        entry.config.shutdown_grace_ms, [this, id, generation] {
            auto found = entries_.find(id);
            if (found == entries_.end() ||
                found->second.generation != generation ||
                !found->second.transport) {
                return;
            }
            found->second.terminate_timer = 0;
            found->second.transport->request_terminate();
            Scope* selected_scope = live_reaping_scope(found->second);
            if (selected_scope == nullptr) {
                found->second.transport->force_kill();
                handle_exit(id, generation, {-1, 9});
                return;
            }
            found->second.kill_timer = scheduler_.call_later(
                found->second.config.shutdown_grace_ms,
                [this, id, generation] {
                    auto selected = entries_.find(id);
                    if (selected != entries_.end() &&
                        selected->second.generation == generation &&
                        selected->second.transport) {
                        selected->second.kill_timer = 0;
                        selected->second.transport->force_kill();
                    }
                }, selected_scope);
        }, reaping_scope);
}

void ViewWorkerSupervisor::shutdown_all(std::string reason) {
    shutting_down_ = true;
    std::vector<std::string> ids;
    ids.reserve(entries_.size());
    for (const auto& [id, entry] : entries_) {
        (void)entry;
        ids.push_back(id);
    }
    for (const std::string& id : ids) {
        stop(id, reason);
    }
}

void ViewWorkerSupervisor::add_frame_observer(FrameObserver observer) {
    if (!observer) {
        throw ViewWorkerSupervisorError(
            "worker frame observer must be callable");
    }
    frame_observers_.push_back(std::move(observer));
}

std::optional<std::uint64_t> ViewWorkerSupervisor::view_model_revision(
    std::string_view view_id, std::string_view component) const {
    const Entry& entry = require(view_id);
    if (!bounded_text(component, 256)) {
        throw ViewWorkerSupervisorError(
            "invalid View-model component name");
    }
    const auto found =
        entry.view_model_revisions.find(std::string(component));
    if (found == entry.view_model_revisions.end()) {
        return std::nullopt;
    }
    return found->second;
}

bool ViewWorkerSupervisor::request_view_model(
    std::string_view view_id, std::string component,
    IpcVmRequestReason reason) {
    Entry& entry = require(view_id);
    const IpcVmRequest request{std::string(view_id), std::move(component),
                               reason};
    (void)ipc_vm_request_to_json(request);
    if (!entry.transport || !entry.handshaken) {
        return false;
    }
    entry.synchronized_components.erase(request.component);
    return send_vm_request(entry, request);
}

ViewWorkerStatus
ViewWorkerSupervisor::status(std::string_view view_id) const {
    return require(view_id).status;
}

void ViewWorkerSupervisor::cancel_timer(Scheduler::TimerId& timer) {
    if (timer != 0) {
        (void)scheduler_.cancel(timer);
        timer = 0;
    }
}

void ViewWorkerSupervisor::cancel_live_timers(Entry& entry) {
    cancel_timer(entry.heartbeat_timer);
    cancel_timer(entry.handshake_timer);
}

void ViewWorkerSupervisor::cancel_all_timers(Entry& entry) {
    cancel_live_timers(entry);
    cancel_timer(entry.restart_timer);
    cancel_timer(entry.terminate_timer);
    cancel_timer(entry.kill_timer);
}

Scope* ViewWorkerSupervisor::live_activity_scope(Entry& entry) const noexcept {
    if (entry.activity_scope == nullptr ||
        entry.activity_scope_lifetime.expired() ||
        entry.activity_scope->cancel_requested() ||
        entry.activity_scope->torn_down()) {
        return nullptr;
    }
    return entry.activity_scope;
}

Scope* ViewWorkerSupervisor::live_reaping_scope(Entry& entry) const noexcept {
    if (entry.reaping_scope == nullptr ||
        entry.reaping_scope_lifetime.expired() ||
        entry.reaping_scope->cancel_requested() ||
        entry.reaping_scope->torn_down()) {
        return nullptr;
    }
    return entry.reaping_scope;
}

void ViewWorkerSupervisor::detach_activity_cleanup(Entry& entry) noexcept {
    if (entry.activity_cleanup_id == 0 || entry.activity_scope == nullptr) {
        return;
    }
    if (!entry.activity_scope_lifetime.expired() &&
        !entry.activity_scope->torn_down()) {
        try {
            (void)entry.activity_scope->remove_cleanup(
                entry.activity_cleanup_id);
        } catch (...) {
            // A concurrently unwinding scope retains only a weak supervisor
            // witness, so leaving the cleanup registered remains safe.
        }
    }
    entry.activity_cleanup_id = 0;
}

void ViewWorkerSupervisor::handle_activity_scope_teardown(
    std::string view_id) noexcept {
    auto found = entries_.find(view_id);
    if (found == entries_.end()) {
        return;
    }
    Entry& entry = found->second;
    entry.activity_cleanup_id = 0;
    try {
        stop(view_id, "View lifecycle scope teardown");
    } catch (...) {
        entry.deliberate_stop = true;
        entry.next_restart_ms = -1;
        cancel_all_timers(entry);
        if (entry.transport) {
            entry.transport->force_kill();
            entry.transport.reset();
        }
        entry.status = ViewWorkerStatus::Stopped;
    }
}

nlohmann::json ViewWorkerSupervisor::inspect() const {
    nlohmann::json workers = nlohmann::json::array();
    for (const auto& [id, entry] : entries_) {
        nlohmann::json view_models = nlohmann::json::array();
        for (const auto& [component, revision] :
             entry.view_model_revisions) {
            view_models.push_back(
                {{"component", component},
                 {"revision", revision},
                 {"synchronized",
                  entry.synchronized_components.count(component) != 0}});
        }
        workers.push_back(
            {{"view", id},
             {"peer_id", entry.config.peer_id},
             {"status", to_string(entry.status)},
             {"pid", entry.transport
                         ? nlohmann::json(entry.transport->pid())
                         : nlohmann::json(nullptr)},
             {"generation", entry.generation},
             {"handshaken", entry.handshaken},
             {"heartbeat_age_ms",
              entry.last_pong_ms < 0
                  ? nlohmann::json(nullptr)
                  : nlohmann::json(
                        std::max<std::int64_t>(0, clock_.now_ms() -
                                                     entry.last_pong_ms))},
             {"missed_heartbeats", entry.missed_heartbeats},
             {"restart_attempts", entry.restart_attempts},
             {"restart_max_attempts",
              entry.config.restart_max_attempts},
             {"next_restart_ms",
              entry.next_restart_ms < 0
                  ? nlohmann::json(nullptr)
                  : nlohmann::json(entry.next_restart_ms)},
             {"last_failure", entry.last_failure},
             {"view_models", std::move(view_models)},
             {"invalid_view_model_payloads",
              entry.invalid_view_model_payloads},
             {"view_model_desyncs", entry.view_model_desyncs}});
    }
    return {{"run_id", run_id_},
            {"shutting_down", shutting_down_},
            {"workers", std::move(workers)}};
}

} // namespace avui
