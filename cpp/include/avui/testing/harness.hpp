// AVUI deterministic test harness — the C++ mirror of Python's
// avui.testing.HeadlessHarness (AVUI-TEST-041) plus the normalized
// pointer/resize injection lanes (AVUI-TEST-042).
//
// One HeadlessHarness owns the whole deterministic runtime composition a real
// application uses: VirtualClock, Application, HeadlessBackend,
// FramePipeline, EventEmitter, CommandRegistry, Router, FocusManager, the M3
// WidgetTree (style/tag/layout wiring, router-root stacking), and a
// RuntimeSession whose event handler routes every backend event through
// events::Router::dispatch_input — the application event router. No
// injection lane bypasses it: injected events ride the same backend
// event path (Backend::push_event -> poll_event -> session pump ->
// queue input lane -> Router::dispatch_input) real terminals feed.
//
// Import/link is side-effect-free (AVUI-TEST-041): construction acquires
// no terminal and starts no provider; nothing runs until start(). Recorded
// state is bounded (backend frame history, the router journal ring).
// Public failures are avui::Error-derived records carrying the same
// stable dotted codes the Python harness raises:
//   runtime.harness_already_started, runtime.harness_queue_rejected,
//   testing.harness_settle_timeout, testing.harness_pointer_out_of_bounds.
//
// settle() mirrors the landed Python primitive (AVUI-TEST-043, agent-101):
// drain every queue lane, await one frame commit, then one virtual-clock
// tick; the bounded failure is the typed settle-timeout record with
// per-lane pending counts, and settle returns immediately once the
// application has finished. No wall-clock waits anywhere (AVUI-TEST-059
// discipline): every bound is drain-cycle- or virtual-time-driven.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/core/error.hpp>
#include <avui/core/geometry.hpp>
#include <avui/events/node.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/engine.hpp>
#include <avui/render/display_list.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/session.hpp>
#include <avui/style/engine.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::testing {

// Python avui.testing.HeadlessConfig mirror: the headless backend config.
using HeadlessConfig = backend::HeadlessBackend::Config;
// Python avui.testing re-exports TrailingSpacePolicy from the backend.
using TrailingSpacePolicy = backend::HeadlessBackend::TrailingSpacePolicy;

// --- typed harness failures (avui::Error-derived, AVUI-TEST-041) ---

// AVUI-TEST-043 record: settle exceeded its bound with runtime work still
// pending. Carries the per-lane pending counts and the settle stage.
class HarnessSettleTimeoutError : public Error {
  public:
    HarnessSettleTimeoutError(std::string app_id, std::string stage,
                              std::int64_t elapsed_ms,
                              std::vector<std::pair<std::string, std::size_t>>
                                  pending_lanes);
};

// AVUI-TEST-042 record: a pointer injection resolved to a point outside
// the terminal screen. Carries the resolved point and the screen bounds.
class HarnessPointerOutOfBoundsError : public Error {
  public:
    HarnessPointerOutOfBoundsError(std::string app_id, std::int32_t x,
                                   std::int32_t y, Size screen);
};

// AVUI-TEST-042 pointer verbs. `Click` is one full press+release pair per
// repetition (activation converges on release, AVUI-EVT-012); `Hover` is a
// motion event; `Down`/`Up` are the bare press/release halves.
enum class PointerVerb : std::uint8_t { Click, Hover, Down, Up };
const char* to_string(PointerVerb verb) noexcept;

// One pointer injection's outcome (AVUI-TEST-042): `landed` is true iff the
// hit-tested target at the resolved point equals the addressed widget —
// hidden or obscured targets report false. `hit_address` is the address
// the hit test actually resolved to (empty when nothing was hit).
struct PointerReport {
    PointerVerb verb = PointerVerb::Click;
    bool landed = false;
    std::string target_address;
    std::string hit_address;
    std::int32_t x = 0; // absolute screen cell the injection addressed
    std::int32_t y = 0;
    std::uint32_t events_injected = 0;
};

// The harness configuration. Defined at namespace scope (like every other
// XxxConfig in the tree) because a nested struct's default member
// initializers cannot be required inside the enclosing class body; the
// public spelling stays HeadlessHarness::Config.
struct HeadlessHarnessConfig {
    std::string id = "test-app";
    Size size{80, 24};
    // Bound on the backend's committed-frame history (P-7).
    std::size_t max_recorded_frames = 1024;
    // Bound on the harness journal ring (bounded recorded state); the
    // oldest entry is dropped and the overflow is counted, never silent.
    std::size_t journal_capacity = 4096;
    // Virtual-time budget for one settle() when the caller passes the
    // default (drain bounds are cycle-driven, never wall-clock).
    std::int64_t settle_timeout_ms = 2000;
};

// Deterministic headless harness over the supported high-level C++ runtime
// (the HeadlessHarness of AVUI-TEST-041/042).
class HeadlessHarness {
  public:
    using Config = HeadlessHarnessConfig;

    // Mounts `root` (the application root widget) without starting the
    // runtime: construction is side-effect-free (no terminal acquisition,
    // no provider start, no cycles run).
    explicit HeadlessHarness(std::unique_ptr<Widget> root,
                             Config config = {});
    ~HeadlessHarness();

    HeadlessHarness(const HeadlessHarness&) = delete;
    HeadlessHarness& operator=(const HeadlessHarness&) = delete;

    // --- composition accessors (the pieces a scenario drives directly) ---
    VirtualClock& clock() { return clock_; }
    const VirtualClock& clock() const { return clock_; }
    Application& application() { return app_; }
    const Application& application() const { return app_; }
    backend::HeadlessBackend& backend() { return backend_; }
    const backend::HeadlessBackend& backend() const { return backend_; }
    render::FramePipeline& pipeline() { return pipeline_; }
    events::Router& router() { return router_; }
    commands::CommandRegistry& commands() { return commands_; }
    focus::FocusManager& focus() { return focus_; }
    WidgetTree& tree() { return tree_; }
    const Widget& root() const { return *root_; }
    Widget& root() { return *root_; }

    // The live runtime session: observation layers (the event tap,
    // AVUI-TEST-044) wrap its delivered-event handler, exactly like
    // Python's harness.observe_events.
    RuntimeSession& session() { return session_; }
    const RuntimeSession& session() const { return session_; }

    // --- lifecycle ---
    // Runs ordered startup through the first committed frame (the runtime
    // session start). Throws the avui::Error record
    // runtime.harness_already_started on a second call.
    void start();
    // True while the started application is still RUNNING.
    bool running() const;
    // Requests clean shutdown and pumps the queue until the application is
    // TERMINATED (bounded; a stuck shutdown fails loudly). Records and
    // returns the exit code. Idempotent: repeated stops add no transitions.
    int stop(int exit_code = 0);
    // Exit code recorded by stop(); -1 until the application finishes.
    int exit_code() const { return exit_code_; }

    // --- driving ---
    // Advances virtual time by `milliseconds` and pumps one runtime cycle
    // (due timers fire in deterministic scheduler order). Returns the new
    // now(). Negative deltas are rejected.
    std::int64_t advance(std::int64_t milliseconds);
    // AVUI-TEST-043 semantics: drain every queue lane, await one frame
    // commit, then one virtual-clock tick. Returns immediately when the
    // application was never started or has already finished. The bounded
    // failure is HarnessSettleTimeoutError (testing.harness_settle_timeout)
    // carrying per-lane pending counts. `timeout_ms < 0` uses the
    // configured default.
    void settle(std::int64_t timeout_ms = -1);
    // Pumps cycles (advancing the virtual clock in `advance_ms` hops)
    // until `predicate` holds. Returns false when the bound is exhausted
    // or the application finishes first; never wall-clock waits.
    bool wait_until(const std::function<bool()>& predicate,
                    std::int64_t timeout_ms,
                    std::int64_t advance_ms = 1,
                    std::string description = "condition");

    // --- injection (all lanes ride the backend event path) ---
    // Injects one normalized Event and wakes the runtime queue. The event
    // is re-stamped with the application sequence/timestamp domain when
    // the session admits it (exactly like a real backend event).
    void inject(Event event);
    // Parses `chord` ("Ctrl+X") and injects input.key.pressed.
    void inject_key(std::string_view chord);
    // Injects one input.text event carrying the whole text (the input
    // normalizer's per-cluster split is a backend-decoding concern; the
    // harness lane mirrors Python's single-event inject_text).
    void inject_text(std::string_view text);

    // AVUI-TEST-042: injects fully-specified normalized pointer events
    // at `target` (a widget instance or its stable avui:// address),
    // `offset_cells` into the target's frame, repeated `times` times
    // (capped at 3), through the backend event path, settling before
    // returning. Reports whether the injection landed (hit-tested target
    // equals the addressed widget; hidden or obscured targets report
    // false). Out-of-screen offsets fail with the typed record
    // testing.harness_pointer_out_of_bounds.
    PointerReport inject_pointer(PointerVerb verb, const events::Node& target,
                                 Point offset_cells, int times = 1);
    PointerReport inject_pointer(PointerVerb verb,
                               std::string_view stable_address,
                               Point offset_cells, int times = 1);
    // AVUI-TEST-042: injects a view.resized event through the backend
    // event path (the backend refreshes its size profile first, exactly
    // as a real terminal does before emitting the notification) and
    // settles before returning.
    void inject_resize(Size new_size);

    // --- observation (bounded recorded state) ---
    std::string plain_text(
        TrailingSpacePolicy policy = TrailingSpacePolicy::Trim) const;
    DisplayList snapshot() const;
    const std::deque<DisplayList>& frames() const {
        return backend_.recorded_frames();
    }
    std::uint64_t recorded_frames_dropped() const {
        return backend_.recorded_frames_dropped();
    }
    // Bounded ring of every routed event (final handled state) plus the
    // command event fan-in. Oldest dropped at journal_capacity and the
    // overflow is counted.
    const std::deque<Event>& journal() const { return journal_; }
    std::uint64_t journal_overflow() const { return journal_overflow_; }

    // --- golden shortcuts (avui::testing/golden.hpp) ---
    void assert_text(std::string_view expected,
                    TrailingSpacePolicy trailing = TrailingSpacePolicy::Trim);
    void assert_display(const DisplayList& expected,
                        bool ignore_sequence = false);

  private:
    static constexpr std::int64_t kSettleTickMs = 1;
    static constexpr int kSettleMaxRounds = 16;
    static constexpr int kSettleMaxCycles = 128;
    static constexpr int kStopMaxCycles = 128;

    void wake();
    bool quiescent();
    void pump_cycle();
    WidgetTree::Config make_tree_config();
    void journal_push(const Event& event);
    const events::Node* resolve_address(std::string_view address) const;
    void push_pointer_event(const char* type, std::int32_t x,
                            std::int32_t y);
    PointerReport inject_pointer_resolved(PointerVerb verb,
                                        const events::Node& target,
                                        Point offset_cells, int times);

    Config config_;
    VirtualClock clock_;
    Application app_;
    backend::HeadlessBackend backend_;
    render::FramePipeline pipeline_;
    EventEmitter emitter_;
    commands::CommandRegistry commands_;
    events::Router router_;
    focus::FocusManager focus_;
    tags::TagIndex tag_index_;
    style::StyleEngine style_engine_;
    layout::LayoutEngine layout_engine_;
    WidgetTree tree_;
    RuntimeSession session_;
    Widget* root_ = nullptr;

    std::deque<Event> journal_;
    std::uint64_t journal_overflow_ = 0;
    bool started_ = false;
    int exit_code_ = -1;
};

} // namespace avui::testing
