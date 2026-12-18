#include <avui/runtime/application.hpp>

#include <utility>

namespace avui {

const char* to_string(AppState state) {
    switch (state) {
    case AppState::CREATED:    return "CREATED";
    case AppState::VALIDATING: return "VALIDATING";
    case AppState::STARTING:   return "STARTING";
    case AppState::RUNNING:    return "RUNNING";
    case AppState::SUSPENDED:  return "SUSPENDED";
    case AppState::STOPPING:   return "STOPPING";
    case AppState::FAILED:     return "FAILED";
    case AppState::TERMINATED: return "TERMINATED";
    }
    return "UNKNOWN";
}

LifecycleError::LifecycleError(AppState current, std::string operation,
                               std::string app_id)
    : Error(std::string("avui lifecycle error: app '") + app_id +
                         "' in state " + to_string(current) +
                         " cannot perform '" + operation + "'", [&] {
        Error::Options options;
        options.code = "runtime.lifecycle_error";
        options.remediation = "Perform the operation from a legal lifecycle state.";
        return options;
    }()),
      current_(current),
      operation_(std::move(operation)),
      app_id_(std::move(app_id)) {}

namespace {

// Legal-transition matrix of §4.3.1 (AVUI-RUN-025).
constexpr std::size_t kStates = 8;
constexpr std::size_t idx(AppState s) { return static_cast<std::size_t>(s); }
// clang-format off
constexpr bool kLegal[kStates][kStates] = {
    // to: CREATED VALIDATING STARTING RUNNING SUSPENDED STOPPING FAILED TERMINATED
    /* CREATED    */ {false, true,  false, false, false, false, true,  true},
    /* VALIDATING */ {false, false, true,  false, false, false, true,  true},
    /* STARTING   */ {false, false, false, true,  false, true,  true,  false},
    /* RUNNING    */ {false, false, false, false, true,  true,  true,  false},
    /* SUSPENDED  */ {false, false, false, true,  false, true,  true,  false},
    /* STOPPING   */ {false, false, false, false, false, false, true,  true},
    /* FAILED     */ {false, false, false, false, false, true,  false, true},
    /* TERMINATED */ {false, false, false, false, false, false, false, false},
};
// clang-format on

// Shutdown grace limit for provider/worker cancellation (§4.3.3 step 4:
// default 3 s).
constexpr std::int64_t kShutdownGraceMs = 3000;

std::string exception_message(const std::exception_ptr& error) {
    try {
        std::rethrow_exception(error);
    } catch (const std::exception& known) {
        return known.what();
    } catch (...) {
        return "non-standard exception";
    }
}

std::string require_app_id(std::string app_id) {
    if (app_id.empty()) {
        throw std::invalid_argument("application id must not be empty");
    }
    return app_id;
}

} // namespace

Application::Application(std::string app_id)
    : app_id_(require_app_id(std::move(app_id))),
      clock_(owned_clock_),
      queue_([this] { return next_sequence(); }),
      root_scope_(ScopeKind::Application, app_id_),
      scheduler_(clock_, queue_, &root_scope_),
      timers_(scheduler_, &root_scope_),
      transitions_(scheduler_, &root_scope_),
      widget_workers_(queue_, scheduler_),
      views_(app_id_, scheduler_, clock_,
             [this] { return next_sequence(); }, &root_scope_) {}

Application::Application(std::string app_id, Clock& clock)
    : app_id_(require_app_id(std::move(app_id))),
      clock_(clock),
      queue_([this] { return next_sequence(); }),
      root_scope_(ScopeKind::Application, app_id_),
      scheduler_(clock_, queue_, &root_scope_),
      timers_(scheduler_, &root_scope_),
      transitions_(scheduler_, &root_scope_),
      widget_workers_(queue_, scheduler_),
      views_(app_id_, scheduler_, clock_,
             [this] { return next_sequence(); }, &root_scope_) {}

bool Application::can_transition(AppState to) const {
    return kLegal[idx(state_)][idx(to)];
}

void Application::transition(AppState to, std::string reason) {
    if (state_ == AppState::STARTING && to == AppState::RUNNING &&
        !first_frame_committed_) {
        throw LifecycleError(state_, "enter RUNNING before first frame commit",
                             app_id_);
    }
    if (!can_transition(to)) {
        throw LifecycleError(state_, std::string("transition to ") +
                                         to_string(to),
                             app_id_);
    }
    const AppState from = state_;
    state_ = to;
    if (to == AppState::SUSPENDED) {
        queue_.set_runtime_suspended(true);
    } else if (from == AppState::SUSPENDED) {
        queue_.set_runtime_suspended(false);
    }
    const LifecycleNotification note{from, to, std::move(reason),
                                     next_sequence()};
    const auto observers = observers_;
    for (const auto& entry : observers) {
        entry.second(note);
    }
}

Application::LifecycleObserverId
Application::add_lifecycle_observer(LifecycleObserver observer) {
    if (!observer) {
        throw std::invalid_argument(
            "lifecycle observer must be callable");
    }
    const LifecycleObserverId id = ++next_lifecycle_observer_id_;
    observers_.emplace_back(id, std::move(observer));
    return id;
}

bool Application::remove_lifecycle_observer(LifecycleObserverId id) {
    for (auto it = observers_.begin(); it != observers_.end(); ++it) {
        if (it->first == id) {
            observers_.erase(it);
            return true;
        }
    }
    return false;
}

const std::vector<std::string>& Application::startup_step_names() {
    // §4.3.3 startup ordering (AVUI-RUN-029).
    static const std::vector<std::string> kSteps = {
        "validate_config",
        "resolve_registrations",
        "construct_graph",
        "install_restoration_hooks",
        "acquire_backend",
        "resolve_theme",
        "mount_tree",
        "init_providers_bindings",
        "establish_initial_focus",
        "commit_first_frame",
        "enter_event_loop",
    };
    return kSteps;
}

const std::vector<std::string>& Application::shutdown_step_names() {
    // §4.3.3 shutdown ordering (AVUI-RUN-030).
    static const std::vector<std::string> kSteps = {
        "record_shutdown_reason",
        "reject_new_work",
        "dispatch_shutdown_events",
        "cancel_providers_workers",
        "unmount_tree",
        "flush_diagnostics",
        "restore_terminal",
        "mark_terminated",
        "apply_exit_policy",
    };
    return kSteps;
}

Application::StepHookId Application::set_step_hook(std::string step_name,
                                                   StepHook hook) {
    if (step_name.empty()) {
        throw std::invalid_argument("step name must not be empty");
    }
    if (!hook) {
        throw std::invalid_argument("step hook must be callable");
    }
    const StepHookId id = ++next_step_hook_id_;
    step_hooks_[std::move(step_name)].push_back(
        StepHookEntry{id, std::move(hook)});
    return id;
}

bool Application::remove_step_hook(StepHookId id) {
    for (auto& named : step_hooks_) {
        auto& entries = named.second;
        for (auto it = entries.begin(); it != entries.end(); ++it) {
            if (it->id == id) {
                entries.erase(it);
                return true;
            }
        }
    }
    return false;
}

bool Application::claim_runtime_session() {
    if (runtime_session_bound_) {
        return false;
    }
    runtime_session_bound_ = true;
    return true;
}

void Application::release_runtime_session() {
    runtime_session_bound_ = false;
}

bool Application::claim_selection_manager() {
    if (selection_manager_bound_) {
        return false;
    }
    selection_manager_bound_ = true;
    return true;
}

void Application::release_selection_manager() {
    selection_manager_bound_ = false;
}

void Application::confirm_first_frame_committed() {
    if (state_ != AppState::STARTING) {
        throw LifecycleError(state_, "confirm first frame commit", app_id_);
    }
    first_frame_committed_ = true;
}

void Application::run_step(
    const std::string& name,
    const std::function<void(Application&)>& action) {
    executed_steps_.push_back(name);
    if (action) {
        action(*this);
    }
    const auto it = step_hooks_.find(name);
    if (it != step_hooks_.end()) {
        const auto entries = it->second;
        for (const auto& entry : entries) {
            entry.hook(*this);
        }
    }
}

void Application::execute_startup_steps() {
    // Steps 1-3 run in VALIDATING, entirely outside terminal mode.
    transition(AppState::VALIDATING, "startup");
    run_step("validate_config", [](Application&) {
        // Declarative runners attach the file-07 validation pipeline here;
        // imperative applications have already built typed objects.
    });
    run_step("resolve_registrations", [](Application&) {
        // Registries validate eagerly; runners attach deferred resolution.
    });
    run_step("construct_graph", [](Application&) {
        // WidgetTree construction performs ID/parentage/cycle verification.
    });

    transition(AppState::STARTING, "validation complete");
    run_step("install_restoration_hooks", [](Application&) {
        // Backend transports install scoped platform hooks during acquisition;
        // RuntimeSession has already established its finally-safe owner.
    });
    run_step("acquire_backend", [](Application&) {
        // RuntimeSession attaches Backend::initialize and mode negotiation.
    });
    run_step("resolve_theme", [](Application&) {
        // Typed Theme instances resolve lazily against the acquired profile;
        // declarative runners may attach explicit initial resolution here.
    });
    run_step("mount_tree", [](Application&) {
        // WidgetTree owns deterministic pre-order lifecycle mounting.
    });
    run_step("init_providers_bindings", [](Application&) {
        // ProviderManager/BindingEngine initialization is attached by hosts.
    });
    run_step("establish_initial_focus", [](Application&) {
        // FocusManager policy is applied by the mounted widget integration.
    });
    run_step("commit_first_frame", [](Application&) {
        // RuntimeSession attaches the required successful FramePipeline pass.
    });

    // STARTING -> RUNNING requires a committed first frame (§4.3.1 rule 2).
    // RuntimeSession or an embedding host must explicitly confirm it.
    transition(AppState::RUNNING, "first frame committed");
    run_step("enter_event_loop", [](Application&) {
        // Step marker: RuntimeSession begins its loop after startup returns,
        // so exceptions remain outside raw terminal mode diagnostics.
    });
}

void Application::run_startup() {
    if (state_ != AppState::CREATED) {
        throw LifecycleError(state_, "startup", app_id_);
    }
    try {
        execute_startup_steps();
    } catch (...) {
        // Failure at or after backend acquisition: terminal restoration is
        // attempted before the failure propagates (AVUI-RUN-029,
        // AVUI-BCK-002).
        // RuntimeSession catches the failure and executes ordered shutdown;
        // Backend::initialize itself rolls back partial acquisition.
        if (state_ != AppState::FAILED && can_transition(AppState::FAILED)) {
            transition(AppState::FAILED, "startup failure");
        }
        throw;
    }
}

namespace {

// Default actions of the §4.3.3 shutdown steps (AVUI-RUN-030).
const std::function<void(Application&)>& default_shutdown_action(
    const std::string& name) {
    static const std::map<std::string, std::function<void(Application&)>>
        kActions = {
            // Step 1: immutable reason, recorded at run_shutdown entry.
            {"record_shutdown_reason", [](Application&) {}},
            // Step 2: reject new non-essential work at the runtime queue.
            {"reject_new_work", [](Application& app) {
                 app.queue().set_shutdown_admission(true);
             }},
            // Step 3: cancellable shutdown-request events.
            {"dispatch_shutdown_events", [](Application&) {
                 // Policy-bearing hosts attach cancellable shutdown events.
             }},
            // Step 4: cancel providers/workers within the grace limit.
            {"cancel_providers_workers", [](Application& app) {
                 app.root_scope().cancel();
                 app.widget_workers().close();
                 (void)app.queue().discard_non_lifecycle();
             }},
            // Step 5: unmount overlays and the root tree, child-first.
            // Host hooks remove and dispose their concrete trees first.
            // Application-owned View/root scope teardown follows the hook
            // batch in run_shutdown(), even when a hook fails.
            {"unmount_tree", [](Application&) {}},
            // Step 6: flush diagnostics and persistence checkpoints.
            {"flush_diagnostics", [](Application&) {
                 // File-13 sinks attach their flush action at this step.
             }},
            // Step 7: restore terminal after child reaping.
            {"restore_terminal", [](Application&) {
                 // RuntimeSession attaches Backend::shutdown here.
             }},
            // Step 8: termination marker.
            {"mark_terminated", [](Application& app) {
                 app.transition(AppState::TERMINATED, app.shutdown_reason());
             }},
            // Step 9: exit policy.
            {"apply_exit_policy", [](Application&) {
                 // The embedding API/runner applies its return/raise policy.
             }},
        };
    return kActions.at(name);
}

} // namespace

void Application::teardown_views_and_root(std::string_view context) noexcept {
    const std::string prefix(context);
    try {
        views_.terminate_all(shutdown_reason_);
    } catch (const std::exception& error) {
        cleanup_errors_.push_back(prefix + " View termination failed: " +
                                  error.what());
    } catch (...) {
        cleanup_errors_.push_back(prefix +
                                  " View termination failed: non-standard "
                                  "exception");
    }
    try {
        views_.end_frame();
    } catch (const ScopeCleanupError& error) {
        for (const auto& nested : error.errors()) {
            cleanup_errors_.push_back(prefix + " View removal failed: " +
                                      exception_message(nested));
        }
    } catch (const std::exception& error) {
        cleanup_errors_.push_back(prefix + " View removal failed: " +
                                  error.what());
    } catch (...) {
        cleanup_errors_.push_back(prefix +
                                  " View removal failed: non-standard "
                                  "exception");
    }
    try {
        root_scope_.teardown(kShutdownGraceMs);
    } catch (const ScopeCleanupError& error) {
        for (const auto& nested : error.errors()) {
            cleanup_errors_.push_back(prefix + " scope cleanup failed: " +
                                      exception_message(nested));
        }
    } catch (const std::exception& error) {
        cleanup_errors_.push_back(prefix + " scope cleanup failed: " +
                                  error.what());
    } catch (...) {
        cleanup_errors_.push_back(prefix +
                                  " scope cleanup failed: non-standard "
                                  "exception");
    }
}

void Application::run_shutdown(std::string reason) {
    // Repeated stop requests create no new transitions (AVUI-RUN-026).
    if (state_ == AppState::STOPPING || state_ == AppState::TERMINATED) {
        return;
    }
    if (shutdown_reason_.empty()) {
        shutdown_reason_ = reason; // immutable once recorded (§4.3.3 step 1)
    }

    // §4.3.1 rule 7: CREATED/VALIDATING abandon before terminal
    // acquisition and require no restoration. Runtime ownership still closes:
    // TERMINATED cannot retain scopes or accept ordinary work.
    if (state_ == AppState::CREATED || state_ == AppState::VALIDATING) {
        try {
            run_step("record_shutdown_reason", default_shutdown_action(
                                                   "record_shutdown_reason"));
        } catch (const std::exception& error) {
            cleanup_errors_.push_back(
                std::string("shutdown step 'record_shutdown_reason' failed: ") +
                error.what());
        } catch (...) {
            cleanup_errors_.push_back(
                "shutdown step 'record_shutdown_reason' failed: "
                "non-standard exception");
        }
        queue_.set_shutdown_admission(true);
        root_scope_.cancel();
        widget_workers_.close();
        (void)queue_.discard_non_lifecycle();
        teardown_views_and_root("early shutdown");
        try {
            transition(AppState::TERMINATED, shutdown_reason_);
        } catch (const std::exception& error) {
            if (state_ != AppState::TERMINATED) {
                throw;
            }
            cleanup_errors_.push_back(
                std::string("termination observer failed: ") + error.what());
        } catch (...) {
            if (state_ != AppState::TERMINATED) {
                throw;
            }
            cleanup_errors_.push_back(
                "termination observer failed: non-standard exception");
        }
        return;
    }

    try {
        transition(AppState::STOPPING, shutdown_reason_);
    } catch (const std::exception& error) {
        // transition() commits state before notifying observers. A hostile
        // observer must not strand the application before restoration.
        if (state_ != AppState::STOPPING) {
            throw;
        }
        cleanup_errors_.push_back(
            std::string("shutdown transition observer failed: ") +
            error.what());
    } catch (...) {
        if (state_ != AppState::STOPPING) {
            throw;
        }
        cleanup_errors_.push_back(
            "shutdown transition observer failed: non-standard exception");
    }

    // Cleanup errors are aggregated, never fatal to the sequence
    // (AVUI-RUN-031): every step runs even when an earlier step failed, so
    // terminal restoration is always attempted.
    for (const auto& name : shutdown_step_names()) {
        try {
            run_step(name, default_shutdown_action(name));
        } catch (const ScopeCleanupError& error) {
            for (const auto& nested : error.errors()) {
                cleanup_errors_.push_back(
                    std::string("shutdown step '") + name +
                    "' failed: " + exception_message(nested));
            }
        } catch (const std::exception& e) {
            cleanup_errors_.push_back(std::string("shutdown step '") + name +
                                      "' failed: " + e.what());
        } catch (...) {
            cleanup_errors_.push_back(std::string("shutdown step '") + name +
                                      "' failed: non-standard exception");
        }
        if (name == "unmount_tree") {
            // Concrete host trees must finish MOUNTED → DISPOSING → DISPOSED
            // while their View/widget scopes are still addressable. Scope
            // finalization is unconditional, so a hostile unmount hook cannot
            // strand the application before restoration.
            teardown_views_and_root("shutdown");
        }
    }
}

std::size_t Application::drain_once() {
    if (state_ != AppState::SUSPENDED) {
        scheduler_.run_due();
    }
    return queue_.drain(kDrainCycleBudget);
}

std::size_t Application::drain(std::size_t max_messages) {
    std::size_t total = 0;
    while (total < max_messages) {
        const std::size_t n = drain_once();
        total += n;
        if (n == 0) {
            break;
        }
    }
    return total;
}

} // namespace avui
