#include <avui/runtime/view.hpp>

#include <algorithm>
#include <cmath>
#include <iterator>
#include <utility>

#include <avui/core/address.hpp>

namespace avui {
namespace {

bool exact_bounded_json(const nlohmann::json& value, std::size_t depth,
                        std::size_t& nodes) {
    ++nodes;
    if (nodes > ViewRegistry::kMaxRetainedNodes ||
        depth > ViewRegistry::kMaxRetainedDepth) {
        return false;
    }
    if (value.is_null() || value.is_boolean() || value.is_number_integer() ||
        value.is_number_unsigned() || value.is_string()) {
        return true;
    }
    if (value.is_number_float()) {
        return std::isfinite(value.get<double>());
    }
    if (value.is_array()) {
        for (const auto& item : value) {
            if (!exact_bounded_json(item, depth + 1, nodes)) {
                return false;
            }
        }
        return true;
    }
    if (value.is_object()) {
        for (const auto& [key, item] : value.items()) {
            (void)key;
            if (!exact_bounded_json(item, depth + 1, nodes)) {
                return false;
            }
        }
        return true;
    }
    return false;
}

} // namespace

const char* to_string(ViewLifecycleMode mode) noexcept {
    switch (mode) {
    case ViewLifecycleMode::InProcess:
        return "in-process";
    case ViewLifecycleMode::IsolationWarmth:
        return "isolation-warmth";
    }
    return "unknown";
}

const char* to_string(ViewState state) noexcept {
    switch (state) {
    case ViewState::ACTIVE:
        return "ACTIVE";
    case ViewState::AVAILABLE:
        return "AVAILABLE";
    case ViewState::UNAVAILABLE:
        return "UNAVAILABLE";
    case ViewState::INACTIVE:
        return "INACTIVE";
    case ViewState::WIP:
        return "WIP";
    case ViewState::TERMINATED:
        return "TERMINATED";
    }
    return "UNKNOWN";
}

ViewLifecycleError::ViewLifecycleError(std::string view_id, ViewState current,
                                       ViewState target,
                                       ViewLifecycleMode mode)
    : Error(
          "avui view lifecycle error: view '" + view_id + "' in state " +
          to_string(current) + " cannot transition to " + to_string(target) +
          " in " + to_string(mode) + " mode", [&] {
        Error::Options options;
        options.code = "runtime.lifecycle_error";
        options.remediation = "Perform the operation from a legal lifecycle state.";
        return options;
    }()),
      view_id_(std::move(view_id)), current_(current), target_(target),
      mode_(mode) {}

ViewModeError::ViewModeError(std::string message, nlohmann::json context)
    : avui::Error(std::move(message), [&] {
          Options options;
          options.code = "runtime.view_mode_error";
          options.scope = ErrorScope::View;
          options.context = std::move(context);
          options.remediation =
              "Register the named mode or activate a registered one.";
          return options;
      }()) {}

ViewRegistry::ViewRegistry(std::string app_id, Scheduler& scheduler,
                           const Clock& clock,
                           SequenceSource sequence_source,
                           Scope* parent_scope)
    : app_id_(std::move(app_id)), scheduler_(scheduler),
      owned_scope_(ScopeKind::Application, "view-registry"),
      parent_scope_(parent_scope != nullptr ? parent_scope : &owned_scope_),
      parent_scope_lifetime_(parent_scope_->lifetime()),
      emitter_(std::move(sequence_source), clock, "runtime:view") {
    if (app_id_.empty()) {
        throw ViewRegistryError("view registry requires an application ID");
    }
    if (parent_scope_->torn_down() || parent_scope_->cancel_requested()) {
        throw ViewRegistryError(
            "view registry requires a live presentation parent scope");
    }
}

ViewRegistry::~ViewRegistry() {
    for (auto& [id, entry] : views_) {
        (void)id;
        cancel_wip(entry);
        try {
            teardown_scope(entry);
        } catch (...) {
            // Destructors cannot report cleanup failures. Normal end-of-frame
            // removal and Application shutdown retain the reporting path.
        }
    }
}

void ViewRegistry::set_mode(ViewLifecycleMode mode) {
    if (!views_.empty()) {
        throw ViewRegistryError(
            "view registry mode is fixed after the first View is registered");
    }
    switch (mode) {
    case ViewLifecycleMode::InProcess:
    case ViewLifecycleMode::IsolationWarmth:
        mode_ = mode;
        return;
    }
    throw ViewRegistryError("view registry mode is invalid");
}

void ViewRegistry::set_wip_timeout_ms(std::int64_t timeout_ms) {
    if (timeout_ms <= 0 || timeout_ms > kMaxWipTimeoutMs) {
        throw ViewRegistryError(
            "view WIP timeout must be in [1, 86400000] milliseconds");
    }
    wip_timeout_ms_ = timeout_ms;
}

void ViewRegistry::add_event_observer(EventObserver observer) {
    if (!observer) {
        throw ViewRegistryError("view event observer must be callable");
    }
    observers_.push_back(std::move(observer));
}

void ViewRegistry::validate_retained_state(const nlohmann::json& state) {
    if (!state.is_object()) {
        throw ViewRegistryError("retained View state must be a JSON object");
    }
    std::size_t nodes = 0;
    if (!exact_bounded_json(state, 0, nodes)) {
        throw ViewRegistryError(
            "retained View state must contain exact bounded JSON values");
    }
    try {
        if (state.dump().size() > kMaxRetainedStateBytes) {
            throw ViewRegistryError(
                "retained View state exceeds the 1 MiB bound");
        }
    } catch (const ViewRegistryError&) {
        throw;
    } catch (const std::exception&) {
        throw ViewRegistryError("retained View state is not serializable");
    }
}

std::string ViewRegistry::address_for(std::string_view view_id) const {
    Address address;
    address.app = app_id_;
    address.chain.emplace_back("view", std::string(view_id));
    const std::string encoded = ::avui::to_string(address);
    if (!::avui::validate(encoded)) {
        throw ViewRegistryError(
            "View identity cannot form a canonical avui:// address");
    }
    return encoded;
}

void ViewRegistry::add(std::string view_id,
                       nlohmann::json retained_state) {
    if (view_id.empty() || view_id.size() > 256 ||
        view_id.find('\0') != std::string::npos) {
        throw ViewRegistryError(
            "View ID must contain 1..256 non-NUL UTF-8 bytes");
    }
    (void)address_for(view_id);
    validate_retained_state(retained_state);
    if (views_.find(view_id) != views_.end()) {
        throw ViewRegistryError("duplicate View ID '" + view_id + "'");
    }
    if (parent_scope_lifetime_.expired() || parent_scope_->torn_down() ||
        parent_scope_->cancel_requested()) {
        throw ViewRegistryError(
            "cannot add a View under a closed presentation scope");
    }
    Entry entry;
    entry.id = view_id;
    entry.retained_state = std::move(retained_state);
    entry.scope = &parent_scope_->create_child(
        ScopeKind::View, "view:" + view_id);
    entry.scope_lifetime = entry.scope->lifetime();
    views_.emplace(std::move(view_id), std::move(entry));
}

bool ViewRegistry::contains(std::string_view view_id) const noexcept {
    return views_.find(std::string(view_id)) != views_.end();
}

std::vector<std::string> ViewRegistry::ids() const {
    std::vector<std::string> result;
    result.reserve(views_.size());
    for (const auto& [id, entry] : views_) {
        (void)entry;
        result.push_back(id);
    }
    return result;
}

ViewRegistry::Entry& ViewRegistry::require(std::string_view view_id) {
    const auto found = views_.find(std::string(view_id));
    if (found == views_.end()) {
        throw ViewRegistryError("unknown View ID '" + std::string(view_id) +
                                "'");
    }
    return found->second;
}

const ViewRegistry::Entry&
ViewRegistry::require(std::string_view view_id) const {
    const auto found = views_.find(std::string(view_id));
    if (found == views_.end()) {
        throw ViewRegistryError("unknown View ID '" + std::string(view_id) +
                                "'");
    }
    return found->second;
}

ViewState ViewRegistry::state(std::string_view view_id) const {
    return require(view_id).state;
}

Availability ViewRegistry::availability(std::string_view view_id) const {
    return require(view_id).availability;
}

bool ViewRegistry::stale(std::string_view view_id) const {
    return require(view_id).stale;
}

Scope& ViewRegistry::lifecycle_scope(std::string_view view_id) {
    Entry& entry = require(view_id);
    if (entry.scope == nullptr || entry.scope_lifetime.expired() ||
        entry.scope->torn_down()) {
        throw ViewRegistryError("View lifecycle scope is no longer live");
    }
    return *entry.scope;
}

bool ViewRegistry::legal(ViewState from, ViewState to) const noexcept {
    if (mode_ == ViewLifecycleMode::InProcess) {
        switch (from) {
        case ViewState::ACTIVE:
            return to == ViewState::INACTIVE ||
                   to == ViewState::TERMINATED;
        case ViewState::INACTIVE:
            return to == ViewState::ACTIVE ||
                   to == ViewState::TERMINATED;
        default:
            return false;
        }
    }

    switch (from) {
    case ViewState::ACTIVE:
        return to == ViewState::AVAILABLE ||
               to == ViewState::UNAVAILABLE ||
               to == ViewState::INACTIVE || to == ViewState::WIP ||
               to == ViewState::TERMINATED;
    case ViewState::AVAILABLE:
        return to == ViewState::ACTIVE || to == ViewState::UNAVAILABLE ||
               to == ViewState::INACTIVE || to == ViewState::WIP ||
               to == ViewState::TERMINATED;
    case ViewState::UNAVAILABLE:
        return to == ViewState::AVAILABLE || to == ViewState::INACTIVE ||
               to == ViewState::WIP || to == ViewState::TERMINATED;
    case ViewState::INACTIVE:
        return to == ViewState::AVAILABLE || to == ViewState::UNAVAILABLE ||
               to == ViewState::WIP || to == ViewState::TERMINATED;
    case ViewState::WIP:
        return to == ViewState::AVAILABLE || to == ViewState::UNAVAILABLE ||
               to == ViewState::TERMINATED;
    case ViewState::TERMINATED:
        return false;
    }
    return false;
}

bool ViewRegistry::can_transition(std::string_view view_id,
                                  ViewState target) const {
    return legal(require(view_id).state, target);
}

Event ViewRegistry::make_event(std::string type, const Entry& entry,
                               nlohmann::json payload) {
    payload["view"] = entry.id;
    payload["state"] = to_string(entry.state);
    Event event = emitter_.emit(std::move(type), std::move(payload),
                                address_for(entry.id), EventPhase::Direct);
    event.payload["sequence"] = event.seq;
    return event;
}

void ViewRegistry::cancel_wip(Entry& entry) {
    if (entry.wip_timer != 0) {
        (void)scheduler_.cancel(entry.wip_timer);
        entry.wip_timer = 0;
    }
    entry.wip_reason.clear();
    entry.wip_deadline_ms = -1;
    entry.in_process_wip = false;
}

void ViewRegistry::arm_wip(Entry& entry) {
    entry.wip_deadline_ms = scheduler_.now_ms() + wip_timeout_ms_;
    const std::string id = entry.id;
    entry.wip_timer = scheduler_.call_at(
        entry.wip_deadline_ms,
        [this, id] { handle_wip_timeout(id); }, entry.scope);
}

void ViewRegistry::cancel_scope(Entry& entry) noexcept {
    if (entry.scope != nullptr && !entry.scope_lifetime.expired() &&
        !entry.scope->torn_down()) {
        entry.scope->cancel();
    }
}

void ViewRegistry::teardown_scope(Entry& entry) {
    if (entry.scope != nullptr && !entry.scope_lifetime.expired() &&
        !entry.scope->torn_down()) {
        entry.scope->teardown();
    }
}

void ViewRegistry::project_full_state(Entry& entry) {
    switch (entry.state) {
    case ViewState::UNAVAILABLE:
        entry.availability = Availability::UNAVAILABLE;
        entry.stale = true;
        break;
    case ViewState::WIP:
        entry.availability = Availability::LOADING;
        break;
    case ViewState::ACTIVE:
    case ViewState::AVAILABLE:
        entry.availability = Availability::AVAILABLE;
        entry.stale = false;
        break;
    case ViewState::INACTIVE:
        entry.availability = Availability::AVAILABLE;
        entry.stale = false;
        break;
    case ViewState::TERMINATED:
        break;
    }
}

std::vector<Event>
ViewRegistry::apply_transition(Entry& entry, ViewState target,
                               const std::string& reason,
                               bool schedule_timeout) {
    const ViewState source = entry.state;
    if (!legal(source, target)) {
        throw ViewLifecycleError(entry.id, source, target, mode_);
    }
    if (target == ViewState::WIP && reason.empty()) {
        throw ViewRegistryError("entering WIP requires a non-empty reason");
    }
    if (target == ViewState::ACTIVE && active_view_.has_value() &&
        *active_view_ != entry.id) {
        throw ViewRegistryError(
            "a presentation scope cannot contain two ACTIVE Views");
    }

    if (source == ViewState::WIP || entry.in_process_wip) {
        cancel_wip(entry);
    }
    if (source == ViewState::ACTIVE) {
        active_view_.reset();
    }
    entry.state = target;
    if (target == ViewState::ACTIVE) {
        active_view_ = entry.id;
    }
    if (target == ViewState::WIP) {
        entry.wip_reason = reason;
        if (schedule_timeout) {
            arm_wip(entry);
        }
    }
    if (target == ViewState::TERMINATED &&
        std::find(pending_removals_.begin(), pending_removals_.end(),
                  entry.id) == pending_removals_.end()) {
        cancel_scope(entry);
        pending_removals_.push_back(entry.id);
    }
    if (mode_ == ViewLifecycleMode::IsolationWarmth) {
        project_full_state(entry);
    }

    std::vector<Event> events;
    events.push_back(make_event(
        "view.state.changed", entry,
        {{"from", to_string(source)},
         {"to", to_string(target)},
         {"reason", reason}}));
    const Event& canonical = events.front();
    entry.history.push_back(ViewTransition{source, target, reason,
                                           canonical.seq, canonical.ts_ms});
    if (entry.history.size() > kMaxTransitionHistory) {
        entry.history.erase(entry.history.begin());
    }

    // Edges into INACTIVE and WIP intentionally have only the canonical
    // signal (§4.3.2). The named deactivation event is the warm
    // ACTIVE -> AVAILABLE edge.
    if (source == ViewState::ACTIVE && target == ViewState::AVAILABLE) {
        events.push_back(make_event(
            "view.deactivated", entry,
            {{"from", to_string(source)},
             {"to", to_string(target)},
             {"reason", reason}}));
    }
    switch (target) {
    case ViewState::ACTIVE:
        events.push_back(make_event(
            "view.activated", entry,
            {{"from", to_string(source)}, {"reason", reason}}));
        break;
    case ViewState::AVAILABLE:
        if (source == ViewState::INACTIVE) {
            events.push_back(make_event(
                "view.revived", entry,
                {{"from", to_string(source)}, {"reason", reason}}));
        } else if (source != ViewState::ACTIVE) {
            events.push_back(make_event(
                "view.available", entry,
                {{"from", to_string(source)}, {"reason", reason}}));
        }
        break;
    case ViewState::UNAVAILABLE:
        events.push_back(make_event(
            "view.unavailable", entry,
            {{"from", to_string(source)}, {"reason", reason}}));
        break;
    case ViewState::TERMINATED:
        events.push_back(make_event(
            "view.terminated", entry,
            {{"from", to_string(source)}, {"reason", reason}}));
        break;
    case ViewState::INACTIVE:
    case ViewState::WIP:
        break;
    }
    return events;
}

void ViewRegistry::publish(std::vector<Event> events) {
    const auto observers = observers_;
    for (Event& event : events) {
        if (event_history_.size() == kMaxEventHistory) {
            event_history_.pop_front();
            ++event_history_dropped_;
        }
        event_history_.push_back(event);
        for (const auto& observer : observers) {
            try {
                observer(event);
            } catch (...) {
                ++observer_failures_;
            }
        }
    }
}

void ViewRegistry::damage_once() {
    const auto full_damage_sink = full_damage_sink_;
    if (full_damage_sink) {
        full_damage_sink();
    }
}

void ViewRegistry::transition(std::string_view view_id, ViewState target,
                              std::string reason) {
    if (target == ViewState::ACTIVE) {
        (void)activate(view_id, std::move(reason));
        return;
    }
    Entry& entry = require(view_id);
    const bool needs_frame = entry.state == ViewState::ACTIVE ||
                             target == ViewState::TERMINATED;
    std::vector<Event> events =
        apply_transition(entry, target, reason);
    if (needs_frame) {
        damage_once();
    }
    publish(std::move(events));
}

bool ViewRegistry::activate(std::string_view view_id, std::string reason) {
    Entry& target = require(view_id);
    if (target.state == ViewState::ACTIVE) {
        return false;
    }
    const ViewState required =
        mode_ == ViewLifecycleMode::InProcess ? ViewState::INACTIVE
                                              : ViewState::AVAILABLE;
    if (target.state != required) {
        throw ViewLifecycleError(target.id, target.state, ViewState::ACTIVE,
                                 mode_);
    }

    std::vector<Event> events;
    if (active_view_.has_value()) {
        Entry& previous = require(*active_view_);
        const ViewState destination =
            mode_ == ViewLifecycleMode::InProcess ? ViewState::INACTIVE
                                                  : ViewState::AVAILABLE;
        std::vector<Event> deactivated =
            apply_transition(previous, destination, reason);
        events.insert(events.end(),
                      std::make_move_iterator(deactivated.begin()),
                      std::make_move_iterator(deactivated.end()));
    }
    std::vector<Event> activated =
        apply_transition(target, ViewState::ACTIVE, reason);
    events.insert(events.end(), std::make_move_iterator(activated.begin()),
                  std::make_move_iterator(activated.end()));

    // Both states are already committed before observers run, and exactly
    // one full-damage request represents the atomic switch.
    damage_once();
    publish(std::move(events));
    return true;
}

void ViewRegistry::set_focus_suspension(FocusSuspend suspend,
                                       FocusRestore restore) {
    if (static_cast<bool>(suspend) != static_cast<bool>(restore)) {
        throw ViewRegistryError(
            "focus suspension requires both a suspend and a restore");
    }
    focus_suspend_ = std::move(suspend);
    focus_restore_ = std::move(restore);
}

bool ViewRegistry::contains_mode(std::string_view name) const noexcept {
    return modes_.find(std::string(name)) != modes_.end();
}

std::vector<std::string> ViewRegistry::mode_names() const {
    std::vector<std::string> result;
    result.reserve(modes_.size());
    for (const auto& [mode_name, group] : modes_) {
        (void)group;
        result.push_back(mode_name);
    }
    return result;
}

void ViewRegistry::require_mode(std::string_view name) const {
    if (modes_.find(std::string(name)) == modes_.end()) {
        throw ViewModeError("unknown view mode '" + std::string(name) + "'",
                           nlohmann::json{{"view_mode", std::string(name)}});
    }
}

std::vector<std::string>
ViewRegistry::mode_views(std::string_view name) const {
    require_mode(name);
    return modes_.at(std::string(name));
}

std::string ViewRegistry::mode_default(std::string_view name) const {
    require_mode(name);
    return mode_defaults_.at(std::string(name));
}

ViewRegistry::ValidatedMode
ViewRegistry::validate_mode(const nlohmann::json& name,
                            const nlohmann::json& view_ids,
                            const nlohmann::json& default_view) {
    if (!name.is_string()) {
        throw ViewModeError(
            "view mode name must contain 1..128 non-NUL UTF-8 bytes");
    }
    const std::string mode_name = name.get<std::string>();
    if (mode_name.empty() || mode_name.find('\0') != std::string::npos ||
        mode_name.size() > kMaxModeNameBytes) {
        throw ViewModeError(
            "view mode name must contain 1..128 non-NUL UTF-8 bytes");
    }
    if (!default_view.is_string()) {
        throw std::invalid_argument("view mode default must be a string");
    }
    const std::string selected_default = default_view.get<std::string>();
    if (!view_ids.is_array()) {
        throw std::invalid_argument(
            "view mode group must be an iterable of View IDs");
    }
    std::vector<std::string> group;
    group.reserve(view_ids.size());
    for (const auto& view_id : view_ids) {
        if (!view_id.is_string()) {
            throw std::invalid_argument(
                "view mode group must be an iterable of View IDs");
        }
        group.push_back(view_id.get<std::string>());
    }
    if (group.empty()) {
        throw ViewModeError("view mode '" + mode_name +
                           "' requires at least one View");
    }
    for (std::size_t index = 0; index < group.size(); ++index) {
        if (std::find(group.begin() + static_cast<std::ptrdiff_t>(index) + 1,
                      group.end(), group[index]) != group.end()) {
            throw ViewModeError("view mode '" + mode_name +
                               "' contains duplicate View IDs");
        }
    }
    for (const std::string& view_id : group) {
        if (!contains(view_id)) {
            throw ViewModeError("view mode '" + mode_name +
                                   "' references unknown View '" + view_id +
                                   "'",
                               nlohmann::json{{"view_mode", mode_name}});
        }
    }
    if (std::find(group.begin(), group.end(), selected_default) ==
        group.end()) {
        throw ViewModeError("view mode '" + mode_name +
                           "' default View '" + selected_default +
                           "' is not a member");
    }
    if (modes_.find(mode_name) != modes_.end()) {
        throw ViewModeError("duplicate view mode '" + mode_name + "'");
    }
    if (group.size() > kMaxViewsPerMode) {
        ++mode_overflow_;
        throw ViewModeError(
            "view mode '" + mode_name + "' exceeds the " +
                std::to_string(kMaxViewsPerMode) + "-View group bound",
            nlohmann::json{{"view_mode", mode_name},
                            {"group_size", group.size()},
                            {"bound", kMaxViewsPerMode}});
    }
    if (modes_.size() >= kMaxModes) {
        ++mode_overflow_;
        throw ViewModeError(
            "view mode table is full (" + std::to_string(kMaxModes) +
                " modes)",
            nlohmann::json{{"view_mode", mode_name},
                            {"mode_count", modes_.size()},
                            {"bound", kMaxModes}});
    }
    return ValidatedMode{std::move(mode_name), std::move(group),
                        std::move(selected_default)};
}

void ViewRegistry::add_mode(std::string name,
                           std::vector<std::string> view_ids,
                           std::string default_view) {
    nlohmann::json group = nlohmann::json::array();
    for (const std::string& view_id : view_ids) {
        group.push_back(view_id);
    }
    ValidatedMode mode =
        validate_mode(nlohmann::json(std::move(name)), std::move(group),
                       nlohmann::json(std::move(default_view)));
    const std::string key = std::move(mode.name);
    modes_[key] = std::move(mode.views);
    mode_defaults_[key] = std::move(mode.default_view);
}

void ViewRegistry::declare_modes(const nlohmann::json& modes) {
    if (!modes.is_object()) {
        throw std::invalid_argument(
            "view modes must be a mapping of mode declarations");
    }
    std::vector<ValidatedMode> validated;
    validated.reserve(modes.size());
    for (const auto& [name, declaration] : modes.items()) {
        if (!declaration.is_object()) {
            throw std::invalid_argument("view mode '" + name +
                                       "' declaration must be a mapping");
        }
        if (declaration.size() != 2 || !declaration.contains("views") ||
            !declaration.contains("default")) {
            throw std::invalid_argument(
                "view mode '" + name +
                "' declaration requires exactly 'views' and 'default'");
        }
        validated.push_back(validate_mode(nlohmann::json(name),
                                        declaration.at("views"),
                                        declaration.at("default")));
    }
    for (ValidatedMode& mode : validated) {
        const std::string key = std::move(mode.name);
        modes_[key] = std::move(mode.views);
        mode_defaults_[key] = std::move(mode.default_view);
    }
}

bool ViewRegistry::activate_mode(std::string_view name, std::string reason) {
    require_mode(name);
    const std::string mode_name(name);
    const std::string target_id = mode_defaults_.at(mode_name);
    if (!contains(target_id)) {
        throw ViewModeError("view mode '" + mode_name +
                               "' references unknown View '" + target_id +
                               "'",
                           nlohmann::json{{"view_mode", mode_name}});
    }
    Entry& target = require(target_id);
    if (target.state == ViewState::ACTIVE) {
        active_mode_ = mode_name;
        return false;
    }
    const ViewState required =
        mode_ == ViewLifecycleMode::InProcess ? ViewState::INACTIVE
                                              : ViewState::AVAILABLE;
    if (target.state != required) {
        throw ViewLifecycleError(target_id, target.state, ViewState::ACTIVE,
                                 mode_);
    }
    const FocusSuspend suspend = focus_suspend_;
    const FocusRestore restore = focus_restore_;
    std::shared_ptr<const void> token;
    if (suspend) {
        token = suspend();
    }
    try {
        const bool switched = activate(target_id, std::move(reason));
        if (suspend && restore) {
            restore(token);
        }
        active_mode_ = mode_name;
        return switched;
    } catch (...) {
        if (suspend && restore) {
            restore(token);
        }
        throw;
    }
}

void ViewRegistry::begin_wip(std::string_view view_id, std::string reason) {
    if (reason.empty()) {
        throw ViewRegistryError("entering WIP requires a non-empty reason");
    }
    Entry& entry = require(view_id);
    if (mode_ == ViewLifecycleMode::IsolationWarmth) {
        transition(view_id, ViewState::WIP, std::move(reason));
        return;
    }
    if (entry.state == ViewState::TERMINATED || entry.in_process_wip) {
        throw ViewLifecycleError(entry.id, entry.state, ViewState::WIP,
                                 mode_);
    }
    if (entry.state == ViewState::ACTIVE) {
        transition(view_id, ViewState::INACTIVE, reason);
    }
    entry.availability = Availability::LOADING;
    entry.stale = false;
    entry.in_process_wip = true;
    entry.wip_reason = std::move(reason);
    arm_wip(entry);
}

void ViewRegistry::complete_wip(std::string_view view_id,
                                std::string reason) {
    Entry& entry = require(view_id);
    if (mode_ == ViewLifecycleMode::IsolationWarmth) {
        if (entry.state != ViewState::WIP) {
            throw ViewLifecycleError(entry.id, entry.state,
                                     ViewState::AVAILABLE, mode_);
        }
        transition(view_id, ViewState::AVAILABLE, std::move(reason));
        return;
    }
    if (!entry.in_process_wip) {
        throw ViewLifecycleError(entry.id, entry.state, ViewState::AVAILABLE,
                                 mode_);
    }
    cancel_wip(entry);
    entry.availability = Availability::AVAILABLE;
    entry.stale = false;
}

void ViewRegistry::fail_wip(std::string_view view_id, std::string reason,
                            bool error) {
    Entry& entry = require(view_id);
    if (mode_ == ViewLifecycleMode::IsolationWarmth) {
        if (entry.state != ViewState::WIP) {
            throw ViewLifecycleError(entry.id, entry.state,
                                     ViewState::UNAVAILABLE, mode_);
        }
        transition(view_id, ViewState::UNAVAILABLE, std::move(reason));
        return;
    }
    if (!entry.in_process_wip) {
        throw ViewLifecycleError(entry.id, entry.state,
                                 ViewState::UNAVAILABLE, mode_);
    }
    cancel_wip(entry);
    entry.availability = error ? Availability::ERROR
                               : Availability::UNAVAILABLE;
    entry.stale = true;
    publish({make_event("view.unavailable", entry,
                        {{"reason", reason},
                         {"availability", to_string(entry.availability)}})});
}

void ViewRegistry::mark_unavailable(std::string_view view_id,
                                    std::string reason, bool error) {
    Entry& entry = require(view_id);
    if (entry.state == ViewState::TERMINATED) {
        throw ViewLifecycleError(entry.id, entry.state,
                                 ViewState::UNAVAILABLE, mode_);
    }
    if (mode_ == ViewLifecycleMode::IsolationWarmth) {
        if (entry.state != ViewState::UNAVAILABLE) {
            transition(view_id, ViewState::UNAVAILABLE, std::move(reason));
        }
        return;
    }
    if (entry.state == ViewState::ACTIVE) {
        transition(view_id, ViewState::INACTIVE, reason);
    }
    cancel_wip(entry);
    entry.availability = error ? Availability::ERROR
                               : Availability::UNAVAILABLE;
    entry.stale = true;
    publish({make_event("view.unavailable", entry,
                        {{"reason", reason},
                         {"availability", to_string(entry.availability)}})});
}

void ViewRegistry::mark_worker_died(std::string_view view_id,
                                    std::string reason) {
    if (mode_ != ViewLifecycleMode::IsolationWarmth) {
        const Entry& entry = require(view_id);
        throw ViewLifecycleError(entry.id, entry.state,
                                 ViewState::UNAVAILABLE, mode_);
    }
    mark_unavailable(view_id, reason, false);
    Entry& entry = require(view_id);
    publish({make_event("view.worker.died", entry,
                        {{"reason", reason}, {"retained_stale", true}})});
}

void ViewRegistry::handle_wip_timeout(std::string view_id) {
    auto found = views_.find(view_id);
    if (found == views_.end()) {
        return;
    }
    Entry& entry = found->second;
    if (mode_ == ViewLifecycleMode::IsolationWarmth) {
        if (entry.state != ViewState::WIP) {
            return;
        }
        const std::string reason = entry.wip_reason;
        const std::int64_t deadline = entry.wip_deadline_ms;
        entry.wip_timer = 0;
        std::vector<Event> events = apply_transition(
            entry, ViewState::UNAVAILABLE, "WIP deadline exceeded", false);
        events.push_back(make_event(
            "view.wip.timeout", entry,
            {{"reason", reason}, {"deadline_ms", deadline}}));
        damage_once();
        publish(std::move(events));
        return;
    }
    if (!entry.in_process_wip) {
        return;
    }
    const std::string reason = entry.wip_reason;
    const std::int64_t deadline = entry.wip_deadline_ms;
    entry.wip_timer = 0;
    cancel_wip(entry);
    entry.availability = Availability::UNAVAILABLE;
    entry.stale = true;
    publish({make_event("view.wip.timeout", entry,
                        {{"reason", reason},
                         {"deadline_ms", deadline},
                         {"availability",
                          to_string(entry.availability)}})});
}

void ViewRegistry::terminate(std::string_view view_id, std::string reason) {
    transition(view_id, ViewState::TERMINATED, std::move(reason));
}

void ViewRegistry::terminate_all(std::string reason) {
    std::vector<std::string> ids;
    ids.reserve(views_.size());
    for (const auto& [id, entry] : views_) {
        if (entry.state != ViewState::TERMINATED) {
            ids.push_back(id);
        }
    }
    for (const std::string& id : ids) {
        terminate(id, reason);
    }
}

void ViewRegistry::set_retained_state(std::string_view view_id,
                                      nlohmann::json retained_state) {
    validate_retained_state(retained_state);
    Entry& entry = require(view_id);
    if (entry.state == ViewState::TERMINATED) {
        throw ViewRegistryError(
            "cannot replace retained state for a TERMINATED View");
    }
    entry.retained_state = std::move(retained_state);
}

const nlohmann::json&
ViewRegistry::retained_state(std::string_view view_id) const {
    return require(view_id).retained_state;
}

const std::vector<ViewTransition>&
ViewRegistry::transition_history(std::string_view view_id) const {
    return require(view_id).history;
}

void ViewRegistry::end_frame() {
    std::vector<std::exception_ptr> cleanup_errors;
    for (const std::string& id : pending_removals_) {
        const auto found = views_.find(id);
        if (found != views_.end() &&
            found->second.state == ViewState::TERMINATED) {
            cancel_wip(found->second);
            try {
                teardown_scope(found->second);
            } catch (const ScopeCleanupError& error) {
                cleanup_errors.insert(cleanup_errors.end(),
                                      error.errors().begin(),
                                      error.errors().end());
            } catch (...) {
                cleanup_errors.push_back(std::current_exception());
            }
            views_.erase(found);
        }
    }
    pending_removals_.clear();
    if (!cleanup_errors.empty()) {
        throw ScopeCleanupError(std::move(cleanup_errors));
    }
}

nlohmann::json ViewRegistry::inspect() const {
    nlohmann::json views = nlohmann::json::array();
    for (const auto& [id, entry] : views_) {
        nlohmann::json history = nlohmann::json::array();
        for (const ViewTransition& transition : entry.history) {
            history.push_back({{"from", to_string(transition.from)},
                               {"to", to_string(transition.to)},
                               {"reason", transition.reason},
                               {"sequence", transition.sequence},
                               {"ts_ms", transition.ts_ms}});
        }
        const bool rendered = entry.state == ViewState::ACTIVE;
        const bool updates = entry.state == ViewState::ACTIVE ||
                             entry.state == ViewState::AVAILABLE ||
                             entry.state == ViewState::WIP;
        const bool worker_alive =
            mode_ == ViewLifecycleMode::IsolationWarmth && updates;
        const bool can_activate =
            mode_ == ViewLifecycleMode::InProcess
                ? entry.state == ViewState::INACTIVE
                : entry.state == ViewState::AVAILABLE;
        views.push_back(
            {{"id", id},
             {"state", to_string(entry.state)},
             {"availability", to_string(entry.availability)},
             {"stale", entry.stale},
             {"rendered", rendered},
             {"receives_data_updates", updates},
             {"worker_alive", worker_alive},
             {"can_activate", can_activate},
             {"retained_state", entry.retained_state},
             {"wip_reason", entry.wip_reason},
             {"wip_deadline_ms",
              entry.wip_deadline_ms < 0
                  ? nlohmann::json(nullptr)
                  : nlohmann::json(entry.wip_deadline_ms)},
             {"pending_removal", entry.state == ViewState::TERMINATED},
             {"history", std::move(history)}});
    }
    nlohmann::json modes = nlohmann::json::array();
    for (const auto& [mode_name, mode_group] : modes_) {
        nlohmann::json group = nlohmann::json::array();
        for (const std::string& view_id : mode_group) {
            group.push_back(view_id);
        }
        modes.push_back({{"name", mode_name},
                        {"views", std::move(group)},
                        {"default", mode_defaults_.at(mode_name)}});
    }
    nlohmann::json events = nlohmann::json::array();
    for (const Event& event : event_history_) {
        events.push_back(event.to_json());
    }
    return {{"mode", to_string(mode_)},
            {"active_view",
             active_view_.has_value() ? nlohmann::json(*active_view_)
                                      : nlohmann::json(nullptr)},
            {"active_mode",
             active_mode_.has_value() ? nlohmann::json(*active_mode_)
                                      : nlohmann::json(nullptr)},
            {"wip_timeout_ms", wip_timeout_ms_},
            {"observer_failures", observer_failures_},
            {"event_history_dropped", event_history_dropped_},
            {"mode_overflow", mode_overflow_},
            {"views", std::move(views)},
            {"modes", std::move(modes)},
            {"recent_events", std::move(events)}};
}

} // namespace avui
