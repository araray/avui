// AVUI deterministic test harness — implementation of the
// avui::testing/harness.hpp contract (AVUI-TEST-041/042/043 discipline).
#include <avui/testing/harness.hpp>

#include <string_view>
#include <utility>

#include <nlohmann/json.hpp>

#include <avui/input/keys.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/predicate.hpp>
#include <avui/testing/golden.hpp>

namespace avui::testing {

namespace {

nlohmann::json pointer_payload(std::int32_t x, std::int32_t y) {
    nlohmann::json payload = nlohmann::json::object();
    payload["x"] = x;
    payload["y"] = y;
    payload["button"] = "left";
    payload["delta_x"] = 0;
    payload["delta_y"] = 0;
    payload["capture"] = false;
    return payload;
}

style::CompiledTheme default_testing_theme() {
    style::Theme theme;
    theme.name = "avui-testing";
    theme.version = "1.0.0";
    tags::TypeRegistry types;
    (void)types.register_type("View");
    style::ThemeCompileResult result = style::compile_theme(theme, &types);
    if (!result.ok()) {
        throw std::runtime_error("default testing theme failed to compile");
    }
    return *result.theme;
}

// Fixed-order per-lane pending counts, non-zero lanes only (the settle record's
// `pending` object and stuck line never carry zero entries).
std::vector<std::pair<std::string, std::size_t>> lane_counts(const Queue& queue) {
    static const char* const kLaneNames[kLaneCount] = {
        "lifecycle", "input", "provider", "timer", "internal"};
    std::vector<std::pair<std::string, std::size_t>> counts;
    for (std::size_t i = 0; i < kLaneCount; ++i) {
        const Lane lane = static_cast<Lane>(i);
        const std::size_t depth = queue.depth(lane);
        if (depth != 0) {
            counts.emplace_back(kLaneNames[i], depth);
        }
    }
    return counts;
}

} // namespace

// --- typed harness failures ---

HarnessSettleTimeoutError::HarnessSettleTimeoutError(
    std::string app_id, std::string stage, std::int64_t elapsed_ms,
    std::vector<std::pair<std::string, std::size_t>> pending_lanes)
    : Error([&] {
          std::string stuck;
          if (pending_lanes.empty()) {
              stuck = "no pending lane work";
          } else {
              for (std::size_t i = 0; i < pending_lanes.size(); ++i) {
                  if (i != 0) {
                      stuck += ", ";
                  }
                  stuck += pending_lanes[i].first;
                  stuck += '=';
                  stuck += std::to_string(pending_lanes[i].second);
              }
          }
          return "headless harness settle timed out at the " + stage +
                 " stage with pending runtime work (" + stuck + ")";
      }(),
      [&] {
          Error::Options options;
          options.code = "testing.harness_settle_timeout";
          options.scope = ErrorScope::Application;
          nlohmann::json context = nlohmann::json::object();
          context["application_id"] = std::move(app_id);
          context["elapsed_ms"] = elapsed_ms;
          nlohmann::json pending = nlohmann::json::object();
          for (const auto& entry : pending_lanes) {
              pending[entry.first] = entry.second;
          }
          context["pending"] = std::move(pending);
          context["stage"] = std::move(stage);
          options.context = std::move(context);
          options.remediation =
              "Inspect the pending lane counts; the lane that never "
              "drains names the producer that is stuck.";
          return options;
      }()) {}

HarnessPointerOutOfBoundsError::HarnessPointerOutOfBoundsError(
    std::string app_id, std::int32_t x, std::int32_t y, Size screen)
    : Error([&] {
          return "headless pointer injection resolved outside the terminal "
                 "screen: (" +
                 std::to_string(x) + ", " + std::to_string(y) +
                 ") is outside " + std::to_string(screen.width) + 'x' +
                 std::to_string(screen.height);
      }(),
      [&] {
          Error::Options options;
          options.code = "testing.harness_pointer_out_of_bounds";
          options.scope = ErrorScope::Application;
          nlohmann::json context = nlohmann::json::object();
          context["application_id"] = std::move(app_id);
          context["x"] = x;
          context["y"] = y;
          nlohmann::json screen_json = nlohmann::json::object();
          screen_json["width"] = screen.width;
          screen_json["height"] = screen.height;
          context["screen"] = std::move(screen_json);
          options.context = std::move(context);
          options.remediation =
              "Inject within the terminal bounds or resize the harness "
              "first.";
          return options;
      }()) {}

const char* to_string(PointerVerb verb) noexcept {
    switch (verb) {
    case PointerVerb::Click: return "click";
    case PointerVerb::Hover: return "hover";
    case PointerVerb::Down:  return "down";
    case PointerVerb::Up:    return "up";
    }
    return "click";
}

// --- construction ---

HeadlessHarness::HeadlessHarness(std::unique_ptr<Widget> root, Config config)
    : config_(std::move(config)),
      app_(config_.id, clock_),
      backend_(backend::HeadlessBackend::Config{config_.size, "1.0",
                                                config_.max_recorded_frames}),
      pipeline_(backend_, clock_),
      emitter_([this] { return app_.next_sequence(); }, clock_,
               "backend:headless"),
      commands_(emitter_),
      router_(emitter_, commands_),
      focus_(emitter_),
      tag_index_(),
      style_engine_(default_testing_theme(), backend_.capabilities()),
      layout_engine_(layout::LayoutEngine::Config{4, std::nullopt}),
      tree_(make_tree_config()),
      session_(app_, backend_, pipeline_) {
    if (!root) {
        throw std::invalid_argument("headless harness requires a root widget");
    }
    if (config_.journal_capacity == 0) {
        throw std::invalid_argument("journal capacity must be positive");
    }
    if (config_.settle_timeout_ms <= 0) {
        throw std::invalid_argument("settle timeout must be positive");
    }
    root_ = &tree_.mount_root(std::move(root));
    pipeline_.set_sequence_source([this] { return app_.next_sequence(); });
    pipeline_.set_style_engine(&style_engine_);
    pipeline_.set_layout_root(root_->layout_node(), &layout_engine_);
    focus::ScopeConfig scope;
    scope.id = "main";
    scope.root = root_;
    focus_.push_scope(scope);
    router_.set_focus_manager(&focus_);
    router_.set_view_id_provider([] { return std::string("main"); });
    commands_.set_event_sink([this](const Event& event) {
        journal_push(event);
    });
    router_.set_journal([this](const Event& event) { journal_push(event); });
    session_.set_event_handler([this](Event& event) {
        router_.dispatch_input(std::move(event));
    });
}

HeadlessHarness::~HeadlessHarness() {
    if (started_ && running()) {
        try {
            stop();
        } catch (...) {
        }
    }
}

WidgetTree::Config HeadlessHarness::make_tree_config() {
    WidgetTree::Config config;
    config.queue = &app_.queue();
    config.tag_index = &tag_index_;
    config.style_engine = &style_engine_;
    config.focus = &focus_;
    config.pipeline = &pipeline_;
    config.scheduler = &app_.scheduler();
    config.commands = &commands_;
    config.router = &router_;
    config.emitter = &emitter_;
    config.parent_scope = &app_.root_scope();
    config.address_prefix =
        "avui://app/" + config_.id + "/view/main/widget/";
    return config;
}

// --- lifecycle ---

void HeadlessHarness::start() {
    if (started_) {
        nlohmann::json context = nlohmann::json::object();
        context["application_id"] = config_.id;
        context["operation"] = "start";
        throw Error("headless harness '" + config_.id +
                       "' has already been started",
                  [&] {
                      Error::Options options;
                      options.code = "runtime.harness_already_started";
                      options.scope = ErrorScope::Application;
                      options.context = std::move(context);
                      options.remediation =
                          "Reuse the active harness or close it before "
                          "creating another run.";
                      return options;
                  }());
    }
    started_ = true;
    session_.start();
}

bool HeadlessHarness::running() const {
    return started_ && app_.state() == AppState::RUNNING;
}

int HeadlessHarness::stop(int exit_code) {
    if (!started_) {
        app_.run_shutdown("headless harness stopped");
        exit_code_ = exit_code;
        return exit_code_;
    }
    if (running()) {
        (void)session_.request_shutdown("headless harness stopped");
        for (int i = 0; i < kStopMaxCycles && running(); ++i) {
            pump_cycle();
        }
        const AppState state = app_.state();
        if (state != AppState::TERMINATED && state != AppState::FAILED) {
            throw std::runtime_error(
                "headless application did not stop in time");
        }
    }
    exit_code_ = exit_code;
    return exit_code_;
}

// --- driving ---

std::int64_t HeadlessHarness::advance(std::int64_t milliseconds) {
    if (milliseconds < 0) {
        throw std::invalid_argument(
            "harness advance delta must be non-negative");
    }
    clock_.advance_ms(milliseconds);
    if (running()) {
        wake();
        pump_cycle();
    }
    return clock_.now_ms();
}

void HeadlessHarness::wake() {
    Message message;
    message.lane = Lane::Internal;
    message.coalesce_key = "testing.harness.wake";
    message.fn = [] {};
    if (app_.queue().post(std::move(message)) == PostResult::Rejected) {
        nlohmann::json context = nlohmann::json::object();
        context["application_id"] = config_.id;
        context["lane"] = "internal";
        throw Error("headless harness wake was rejected by the runtime queue",
                   [&] {
                       Error::Options options;
                       options.code = "runtime.harness_queue_rejected";
                       options.scope = ErrorScope::Application;
                       options.retry_safe = true;
                       options.context = std::move(context);
                       options.remediation =
                           "Drain the bounded runtime queue and retry the "
                           "harness operation.";
                       return options;
                   }());
    }
}

bool HeadlessHarness::quiescent() {
    if (backend_.pending_events() != 0) {
        return false;
    }
    if (app_.queue().total_depth() != 0) {
        return false;
    }
    const std::int64_t deadline = app_.scheduler().next_deadline_ms();
    return deadline == Scheduler::kNoTimer || deadline > clock_.now_ms();
}

void HeadlessHarness::pump_cycle() {
    if (!running()) {
        return;
    }
    session_.run_cycle();
}

void HeadlessHarness::settle(std::int64_t timeout_ms) {
    if (timeout_ms == 0) {
        throw std::invalid_argument("settle timeout must be non-zero");
    }
    if (timeout_ms < 0) {
        timeout_ms = config_.settle_timeout_ms;
    }
    if (!started_ || app_.state() != AppState::RUNNING) {
        return;
    }
    const std::int64_t start_ms = clock_.now_ms();
    const std::int64_t budget_ms = start_ms + timeout_ms;
    bool settled = false;
    std::string stage = "drain";
    for (int round = 0; round < kSettleMaxRounds && !settled; ++round) {
        stage = "drain";
        int pumps = 0;
        while (!quiescent()) {
            if (clock_.now_ms() >= budget_ms || ++pumps > kSettleMaxCycles) {
                throw HarnessSettleTimeoutError(config_.id, stage,
                                               clock_.now_ms() - start_ms,
                                               lane_counts(app_.queue()));
            }
            pump_cycle();
            if (!running()) {
                return;
            }
        }
        stage = "frame";
        if (pipeline_.work_pending()) {
            const std::uint64_t last = backend_.commits_succeeded();
            int frame_pumps = 0;
            while (backend_.commits_succeeded() <= last) {
                if (!pipeline_.work_pending()) {
                    break;
                }
                if (clock_.now_ms() >= budget_ms ||
                    ++frame_pumps > kSettleMaxCycles) {
                    throw HarnessSettleTimeoutError(
                        config_.id, stage, clock_.now_ms() - start_ms,
                        lane_counts(app_.queue()));
                }
                const std::int64_t deadline = pipeline_.next_frame_deadline_ms();
                if (deadline > clock_.now_ms()) {
                    clock_.advance_ms(deadline - clock_.now_ms());
                }
                pump_cycle();
                if (!running()) {
                    return;
                }
            }
        }
        if (!running()) {
            return;
        }
        if (quiescent() && !pipeline_.work_pending()) {
            settled = true;
        }
    }
    if (!settled) {
        throw HarnessSettleTimeoutError(config_.id, stage,
                                       clock_.now_ms() - start_ms,
                                       lane_counts(app_.queue()));
    }
    clock_.advance_ms(kSettleTickMs);
    try {
        wake();
    } catch (const Error&) {
        if (running()) {
            throw;
        }
        return;
    }
    if (running()) {
        pump_cycle();
    }
}

bool HeadlessHarness::wait_until(const std::function<bool()>& predicate,
                                std::int64_t timeout_ms,
                                std::int64_t advance_ms,
                                std::string description) {
    if (!predicate) {
        throw std::invalid_argument("wait_until predicate must be callable");
    }
    if (timeout_ms <= 0) {
        throw std::invalid_argument("wait_until timeout must be positive");
    }
    if (advance_ms < 0) {
        throw std::invalid_argument(
            "wait_until advance step must be non-negative");
    }
    if (description.empty()) {
        throw std::invalid_argument(
            "wait_until description must be non-empty");
    }
    const std::int64_t deadline_ms = clock_.now_ms() + timeout_ms;
    int pumps = 0;
    while (!predicate()) {
        if (!running()) {
            return false;
        }
        if (advance_ms == 0 && ++pumps > kSettleMaxCycles) {
            return false;
        }
        if (advance_ms > 0) {
            clock_.advance_ms(advance_ms);
        }
        if (clock_.now_ms() >= deadline_ms) {
            return false;
        }
        wake();
        pump_cycle();
    }
    return true;
}

// --- injection ---

void HeadlessHarness::inject(Event event) {
    backend_.push_event(std::move(event));
    wake();
}

void HeadlessHarness::inject_key(std::string_view chord) {
    input::KeyChord parsed;
    try {
        parsed = input::parse_key_chord(chord);
    } catch (const input::KeyError&) {
        throw std::invalid_argument("unknown key chord: " +
                                   std::string(chord));
    }
    Event event;
    event.type = "input.key.pressed";
    event.source = "backend:headless";
    event.payload = nlohmann::json::object();
    event.payload["key"] = parsed.base;
    event.modifiers = parsed.modifiers;
    inject(std::move(event));
}

void HeadlessHarness::inject_text(std::string_view text) {
    Event event;
    event.type = "input.text";
    event.source = "backend:headless";
    event.payload = nlohmann::json::object();
    event.payload["text"] = std::string(text);
    inject(std::move(event));
}

const events::Node* HeadlessHarness::resolve_address(
    std::string_view address) const {
    const std::string_view prefix = "avui://";
    if (address.size() < prefix.size() ||
        address.compare(0, prefix.size(), prefix) != 0) {
        return nullptr;
    }
    const std::size_t widget_at = address.rfind("widget/");
    if (widget_at == std::string_view::npos) {
        return nullptr;
    }
    const std::string_view segment = address.substr(widget_at + 7);
    if (segment.empty() || segment.find('/') != std::string_view::npos) {
        return nullptr;
    }
    return tree_.find(segment);
}

void HeadlessHarness::push_pointer_event(const char* type, std::int32_t x,
                                        std::int32_t y) {
    Event event;
    event.type = type;
    event.source = "backend:headless";
    event.payload = pointer_payload(x, y);
    backend_.push_event(std::move(event)); // settle() wakes once, not per event
}

PointerReport HeadlessHarness::inject_pointer(PointerVerb verb,
                                            const events::Node& target,
                                            Point offset_cells, int times) {
    return inject_pointer_resolved(verb, target, offset_cells, times);
}

PointerReport HeadlessHarness::inject_pointer(PointerVerb verb,
                                            std::string_view stable_address,
                                            Point offset_cells, int times) {
    const events::Node* target = resolve_address(stable_address);
    if (target == nullptr) {
        throw std::invalid_argument(
            "headless pointer address is not mounted: " +
            std::string(stable_address));
    }
    return inject_pointer_resolved(verb, *target, offset_cells, times);
}

PointerReport HeadlessHarness::inject_pointer_resolved(
    PointerVerb verb, const events::Node& target, Point offset_cells,
    int times) {
    if (times < 1 || times > 3) {
        throw std::invalid_argument(
            "pointer injection repetitions must be between 1 and 3");
    }
    const Rect frame = target.frame_rect();
    const std::int32_t x = frame.origin.x + offset_cells.x;
    const std::int32_t y = frame.origin.y + offset_cells.y;
    const Size screen = backend_.size();
    if (x < 0 || y < 0 || x >= screen.width || y >= screen.height) {
        // Fail before anything is pushed: no partial injection state.
        throw HarnessPointerOutOfBoundsError(config_.id, x, y, screen);
    }
    const events::HitResult hit =
        events::hit_test(router_.roots(), Point{x, y});
    PointerReport report;
    report.verb = verb;
    report.target_address = target.address();
    report.hit_address =
        hit.target != nullptr ? hit.target->address() : std::string();
    report.landed = hit.target == &target;
    report.x = x;
    report.y = y;
    switch (verb) {
    case PointerVerb::Click:
        for (int i = 0; i < times; ++i) {
            push_pointer_event("input.mouse.pressed", x, y);
            push_pointer_event("input.mouse.released", x, y);
        }
        report.events_injected = static_cast<std::uint32_t>(2 * times);
        break;
    case PointerVerb::Hover:
        push_pointer_event("input.mouse.moved", x, y);
        report.events_injected = 1;
        break;
    case PointerVerb::Down:
        for (int i = 0; i < times; ++i) {
            push_pointer_event("input.mouse.pressed", x, y);
        }
        report.events_injected = static_cast<std::uint32_t>(times);
        break;
    case PointerVerb::Up:
        for (int i = 0; i < times; ++i) {
            push_pointer_event("input.mouse.released", x, y);
        }
        report.events_injected = static_cast<std::uint32_t>(times);
        break;
    }
    settle();
    return report;
}

void HeadlessHarness::inject_resize(Size new_size) {
    const Size old = backend_.size();
    backend_.resize(new_size);
    Event event;
    event.type = "view.resized";
    event.source = "backend:headless";
    event.phase = EventPhase::Direct;
    nlohmann::json payload = nlohmann::json::object();
    nlohmann::json old_json = nlohmann::json::object();
    old_json["width"] = old.width;
    old_json["height"] = old.height;
    payload["old"] = old_json;
    nlohmann::json new_json = nlohmann::json::object();
    new_json["width"] = new_size.width;
    new_json["height"] = new_size.height;
    payload["new"] = new_json;
    event.payload = std::move(payload);
    backend_.push_event(std::move(event));
    settle();
}

// --- observation ---

void HeadlessHarness::journal_push(const Event& event) {
    journal_.push_back(event);
    while (journal_.size() > config_.journal_capacity) {
        journal_.pop_front();
        ++journal_overflow_;
    }
}

std::string HeadlessHarness::plain_text(TrailingSpacePolicy policy) const {
    return backend_.plain_text(policy);
}

DisplayList HeadlessHarness::snapshot() const { return backend_.snapshot(); }

void HeadlessHarness::assert_text(std::string_view expected,
                                  TrailingSpacePolicy trailing) {
    assert_plain_text(backend_, expected, trailing);
}

void HeadlessHarness::assert_display(const DisplayList& expected,
                                    bool ignore_sequence) {
    assert_display_list(backend_.snapshot(), expected, ignore_sequence);
}

} // namespace avui::testing
