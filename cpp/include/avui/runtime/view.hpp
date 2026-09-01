// Application-owned View lifecycle registry — file 03 §4.3.2.
//
// The default in-process profile exposes only ACTIVE / INACTIVE /
// TERMINATED. Enabling isolation/warmth selects the complete six-state
// machine, guarded WIP deadlines, two-step activation, and retained stale
// view-model behavior (AVUI-RUN-027/028/043). The registry owns no terminal
// object; RuntimeSession supplies one full-damage callback so an atomic view
// switch produces exactly one repaint request.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/state.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui {

enum class ViewLifecycleMode : std::uint8_t {
    InProcess,
    IsolationWarmth,
};

enum class ViewState : std::uint8_t {
    ACTIVE,
    AVAILABLE,
    UNAVAILABLE,
    INACTIVE,
    WIP,
    TERMINATED,
};

const char* to_string(ViewLifecycleMode mode) noexcept;
const char* to_string(ViewState state) noexcept;

class ViewRegistryError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

// Typed illegal-edge failure (AVUI-RUN-027/028).
class ViewLifecycleError : public std::runtime_error {
public:
    ViewLifecycleError(std::string view_id, ViewState current,
                       ViewState target, ViewLifecycleMode mode);

    const std::string& view_id() const noexcept { return view_id_; }
    ViewState current_state() const noexcept { return current_; }
    ViewState target_state() const noexcept { return target_; }
    ViewLifecycleMode mode() const noexcept { return mode_; }

private:
    std::string view_id_;
    ViewState current_;
    ViewState target_;
    ViewLifecycleMode mode_;
};

struct ViewTransition {
    ViewState from = ViewState::INACTIVE;
    ViewState to = ViewState::INACTIVE;
    std::string reason;
    std::uint64_t sequence = 0;
    std::int64_t ts_ms = 0;
};

class ViewRegistry {
public:
    using SequenceSource = std::function<std::uint64_t()>;
    using EventObserver = std::function<void(const Event&)>;
    using FullDamageSink = std::function<void()>;

    static constexpr std::int64_t kDefaultWipTimeoutMs = 60'000;
    static constexpr std::int64_t kMaxWipTimeoutMs = 86'400'000;
    static constexpr std::size_t kMaxRetainedStateBytes = 1024 * 1024;
    static constexpr std::size_t kMaxRetainedDepth = 64;
    static constexpr std::size_t kMaxRetainedNodes = 100'000;
    static constexpr std::size_t kMaxTransitionHistory = 128;
    static constexpr std::size_t kMaxEventHistory = 256;

    ViewRegistry(std::string app_id, Scheduler& scheduler, const Clock& clock,
                 SequenceSource sequence_source,
                 Scope* parent_scope = nullptr);
    ~ViewRegistry();

    ViewRegistry(const ViewRegistry&) = delete;
    ViewRegistry& operator=(const ViewRegistry&) = delete;

    ViewLifecycleMode mode() const noexcept { return mode_; }
    // Mode is fixed after the first View is registered.
    void set_mode(ViewLifecycleMode mode);

    std::int64_t wip_timeout_ms() const noexcept { return wip_timeout_ms_; }
    void set_wip_timeout_ms(std::int64_t timeout_ms);

    void set_full_damage_sink(FullDamageSink sink) {
        full_damage_sink_ = std::move(sink);
    }
    void add_event_observer(EventObserver observer);

    void add(std::string view_id,
             nlohmann::json retained_state = nlohmann::json::object());
    bool contains(std::string_view view_id) const noexcept;
    std::size_t size() const noexcept { return views_.size(); }
    std::vector<std::string> ids() const;
    std::optional<std::string> active_view() const { return active_view_; }

    ViewState state(std::string_view view_id) const;
    Availability availability(std::string_view view_id) const;
    bool stale(std::string_view view_id) const;
    bool can_transition(std::string_view view_id, ViewState target) const;

    // The View's presentation lifecycle scope. Widgets, liveness probes, and
    // restart work belong here; process-reaping grace work deliberately does
    // not, because it must survive View teardown.
    Scope& lifecycle_scope(std::string_view view_id);

    // Exact §4.3.2 transition matrix. ACTIVE must be entered through
    // activate() so an existing ACTIVE View can be switched atomically.
    void transition(std::string_view view_id, ViewState target,
                    std::string reason);
    bool activate(std::string_view view_id, std::string reason);

    // Profile-neutral helpers. In the full machine these enter/leave WIP or
    // UNAVAILABLE directly; in-process they retain INACTIVE and project the
    // distinction through the orthogonal availability dimension.
    void begin_wip(std::string_view view_id, std::string reason);
    void complete_wip(std::string_view view_id, std::string reason);
    void fail_wip(std::string_view view_id, std::string reason,
                  bool error = true);
    void mark_unavailable(std::string_view view_id, std::string reason,
                          bool error = false);
    void mark_worker_died(std::string_view view_id, std::string reason);
    void terminate(std::string_view view_id, std::string reason);
    void terminate_all(std::string reason);

    // The arbiter owns this copy; workers may replace it only by posting a
    // bounded value to the runtime queue. It therefore survives worker death
    // and reaping (AVUI-RUN-043).
    void set_retained_state(std::string_view view_id,
                            nlohmann::json retained_state);
    const nlohmann::json& retained_state(std::string_view view_id) const;
    const std::vector<ViewTransition>&
    transition_history(std::string_view view_id) const;

    // TERMINATED entries remain addressable until this frame boundary.
    void end_frame();

    const std::deque<Event>& event_history() const noexcept {
        return event_history_;
    }
    std::uint64_t observer_failures() const noexcept {
        return observer_failures_;
    }
    std::uint64_t event_history_dropped() const noexcept {
        return event_history_dropped_;
    }
    nlohmann::json inspect() const;

private:
    struct Entry {
        std::string id;
        ViewState state = ViewState::INACTIVE;
        Availability availability = Availability::AVAILABLE;
        bool stale = false;
        nlohmann::json retained_state = nlohmann::json::object();
        std::vector<ViewTransition> history;
        std::string wip_reason;
        std::int64_t wip_deadline_ms = -1;
        Scheduler::TimerId wip_timer = 0;
        bool in_process_wip = false;
        Scope* scope = nullptr;
        std::weak_ptr<const void> scope_lifetime;
    };

    Entry& require(std::string_view view_id);
    const Entry& require(std::string_view view_id) const;
    static void validate_retained_state(const nlohmann::json& state);
    bool legal(ViewState from, ViewState to) const noexcept;
    std::vector<Event> apply_transition(Entry& entry, ViewState target,
                                        const std::string& reason,
                                        bool schedule_timeout = true);
    Event make_event(std::string type, const Entry& entry,
                     nlohmann::json payload);
    void publish(std::vector<Event> events);
    void damage_once();
    void cancel_wip(Entry& entry);
    void arm_wip(Entry& entry);
    void cancel_scope(Entry& entry) noexcept;
    void teardown_scope(Entry& entry);
    void handle_wip_timeout(std::string view_id);
    void project_full_state(Entry& entry);
    std::string address_for(std::string_view view_id) const;

    std::string app_id_;
    Scheduler& scheduler_;
    Scope owned_scope_;
    Scope* parent_scope_;
    std::weak_ptr<const void> parent_scope_lifetime_;
    EventEmitter emitter_;
    ViewLifecycleMode mode_ = ViewLifecycleMode::InProcess;
    std::int64_t wip_timeout_ms_ = kDefaultWipTimeoutMs;
    std::map<std::string, Entry> views_;
    std::optional<std::string> active_view_;
    std::vector<std::string> pending_removals_;
    std::vector<EventObserver> observers_;
    FullDamageSink full_damage_sink_;
    std::deque<Event> event_history_;
    std::uint64_t observer_failures_ = 0;
    std::uint64_t event_history_dropped_ = 0;
};

} // namespace avui
