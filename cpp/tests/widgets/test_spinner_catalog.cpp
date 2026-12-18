// Spinner-backed LOADING surfaces (AVUI-OBS-022/023/024, AVUI-WID-056).
//
// Coverage mirrors python/tests/test_loading_spinners.py: the registered
// spinner catalog, the animated LOADING placeholder, the StatusBar busy
// field, and the container `loading` overlay — registry bounds and
// duplicate/capacity rejection, static default byte-parity,
// scheduler-tick-driven advance, reduced-motion static frames, the a11y
// `announced` key, overflow invariance against a non-animated twin,
// input non-interference, and no new spinner widget family.
//
// Twin deviations: the mutation tests use a fresh SpinnerRegistry
// (isolation from the process-wide catalog the Python twin mutates),
// there is no monkeypatch registry-swap test (no unregister API; the
// self-heal branch is covered by the reduced-motion edge), and the C++
// StatusBar keeps resolved_widths private, so width invariance is
// proven through measure() equality and byte-identical painted rows.
#include <gtest/gtest.h>

#include <algorithm>
#include <cctype>
#include <memory>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include <avui/events/node.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/property.hpp>
#include <avui/widget/registry.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/spinner_catalog.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/text_view.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig c;
    c.id = std::move(id);
    return c;
}

// The ten `dots` glyphs, byte-exact UTF-8 (U+280B, U+2819, U+2839, …).
const char* const kDots[10] = {
    "\xE2\xA0\x8B", "\xE2\xA0\x99", "\xE2\xA0\xB9", "\xE2\xA0\xB8",
    "\xE2\xA0\xBC", "\xE2\xA0\xB4", "\xE2\xA0\xA6", "\xE2\xA0\xA7",
    "\xE2\xA0\x87", "\xE2\xA0\x8F",
};

std::string widget_row(Widget& widget, std::int32_t width,
                      std::int32_t height = 1, std::int32_t row = 0) {
    layout::LayoutContext layout;
    widget.measure(layout, Size{width, height});
    widget.arrange(layout, Rect{0, 0, width, height});
    Canvas canvas(Size{width, height});
    Painter painter(canvas, Rect{0, 0, width, height});
    widget.paint(painter);
    std::string out;
    for (std::int32_t x = 0; x < width; ++x) {
        out += canvas.cell(Point{x, row}).grapheme;
    }
    return out;
}

std::string placeholder_row(std::int32_t width) {
    return std::string(kLoadingPlaceholder) +
           std::string(static_cast<std::size_t>(width - 8), ' ');
}

// One mounted tree per instance; each mount() replaces the previous tree,
// so finish a site's asserts before mounting the next one.
struct LoadingHarness {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    std::unique_ptr<WidgetTree> tree;

    Widget& mount(std::unique_ptr<Widget> owner, bool reduced = false) {
        scheduler.set_reduced_motion(reduced);
        WidgetTree::Config tree_config;
        tree_config.queue = &queue;
        tree_config.scheduler = &scheduler;
        tree = std::make_unique<WidgetTree>(tree_config);
        Widget& root = tree->mount_root(std::move(owner));
        queue.drain();
        // C++ twin deviation: DataWidget arms its LOADING timer at the
        // first-frame commit hook (on_ready — the dispatch point every
        // app frame reaches), so the harness notifies the commit exactly
        // as the render pipeline does; StatusBar and ClippedContainer
        // arm at their own on_mount overrides.
        tree->note_frame_committed();
        queue.drain();
        return root;
    }
};

// -- OBS-022/WID-056: the catalog ------------------------------------------

TEST(SpinnerCatalog, IsBoundedClosedAndMonochromeDistinguishable) {
    SpinnerRegistry& registry = default_spinner_registry();
    const std::vector<std::string> names = registry.names();
    ASSERT_EQ(names.size(), 10u);
    EXPECT_EQ(names[0], kDefaultSpinnerName);
    EXPECT_NE(std::find(names.begin(), names.end(), "bouncingBar"),
              names.end());
    EXPECT_NE(std::find(names.begin(), names.end(), "toggle"), names.end());

    for (const std::string& name : names) {
        const SpinnerSpec* spec = registry.lookup(name);
        ASSERT_NE(spec, nullptr) << name;
        ASSERT_GE(spec->frames.size(), 1u);
        ASSERT_LE(spec->frames.size(), kMaxSpinnerFrames);
        // Monochrome distinguishability: every mood cycles at least two
        // distinct non-empty glyphs, so advance is visible without
        // color.
        const std::set<std::string> distinct(spec->frames.begin(),
                                            spec->frames.end());
        ASSERT_GE(distinct.size(), 2u) << name;
        for (const std::string& frame : spec->frames) {
            ASSERT_FALSE(frame.empty());
            ASSERT_LE(frame.size(), kMaxSpinnerFrameBytes);
        }
        ASSERT_GE(spec->interval_frames, 1);
        ASSERT_LE(spec->interval_frames, kMaxSpinnerIntervalFrames);
        const std::int64_t cycle =
            static_cast<std::int64_t>(spec->frames.size()) *
            spec->interval_frames;
        std::set<std::string> seen;
        for (std::int64_t phase = 0; phase < cycle; ++phase) {
            const std::string* frame = registry.frame_at(name, phase);
            ASSERT_NE(frame, nullptr) << name << " phase " << phase;
            seen.insert(*frame);
        }
        EXPECT_EQ(seen, distinct) << name;
    }

    // Stride: `line` holds each glyph for two ticks.
    EXPECT_EQ(*registry.frame_at("line", 0), "|");
    EXPECT_EQ(*registry.frame_at("line", 1), "|");
    EXPECT_EQ(*registry.frame_at("line", 2), "/");
    EXPECT_EQ(*registry.frame_at("line", 4), "-");
    EXPECT_EQ(*registry.frame_at("line", 6), "\\");
    EXPECT_EQ(*registry.frame_at("line", 7), "\\");
    EXPECT_EQ(*registry.frame_at("line", 8), "|");
    // Dots advance every tick and wrap at the cycle bound.
    for (int phase = 0; phase < 10; ++phase) {
        EXPECT_EQ(*registry.frame_at("dots", phase), std::string(kDots[phase]))
            << phase;
    }
    EXPECT_EQ(*registry.frame_at("dots", 10), std::string(kDots[0]));
    EXPECT_EQ(*registry.frame_at("dots", 11), std::string(kDots[1]));

    // Unknown names degrade (no throw, no hang): render-time lookups
    // return nullptr so callers fall back to the static placeholder.
    EXPECT_EQ(registry.lookup("nope"), nullptr);
    EXPECT_EQ(registry.frame_at("nope", 3), nullptr);
}

TEST(SpinnerRegistry, RejectsOutOfBoundsAndDuplicates) {
    // A fresh registry, isolated from the process-wide catalog.
    SpinnerRegistry registry;
    const SpinnerSpec fresh{"fresh", {"a", "b"}, 1};
    ASSERT_TRUE(registry.register_spec(fresh).ok);
    // An identical re-registration is idempotent; a conflicting spec
    // with a taken name is refused with a diagnostic, never a throw.
    ASSERT_TRUE(registry.register_spec(fresh).ok);
    const SpinnerRegistrationResult refused =
        registry.register_spec({"fresh", {"z"}, 1});
    ASSERT_FALSE(refused.ok);
    EXPECT_NE(refused.diagnostic.find("duplicate"), std::string::npos);

    const std::pair<SpinnerSpec, const char*> bad[] = {
        {SpinnerSpec{"gap", {}, 1}, "1 to"},
        {SpinnerSpec{"gap", std::vector<std::string>(17, "x"), 1}, "1 to"},
        {SpinnerSpec{"gap", {""}, 1}, "non-empty"},
        {SpinnerSpec{"gap", {std::string(257, 'x')}, 1}, "exceed"},
        {SpinnerSpec{std::string(65, 'g'), {"x"}, 1}, "exceed"},
        {SpinnerSpec{"gap", {"x"}, 0}, "integer in"},
        {SpinnerSpec{"gap", {"x"}, 17}, "integer in"},
    };
    for (const auto& entry : bad) {
        const SpinnerRegistrationResult result =
            registry.register_spec(entry.first);
        ASSERT_FALSE(result.ok) << entry.first.name;
        EXPECT_NE(result.diagnostic.find(entry.second), std::string::npos)
            << entry.first.name << ": " << result.diagnostic;
    }

    // Capacity: a fresh registry accepts exactly kMaxSpinnerNames and
    // refuses the 65th.
    SpinnerRegistry bounded;
    for (std::size_t index = 0; index < kMaxSpinnerNames; ++index) {
        const std::string name = "s" + std::to_string(index);
        ASSERT_TRUE(bounded.register_spec({name, {"x", "y"}, 1}).ok)
            << name;
    }
    const SpinnerRegistrationResult extra =
        bounded.register_spec({"s65", {"x", "y"}, 1});
    ASSERT_FALSE(extra.ok);
    EXPECT_NE(extra.diagnostic.find("64"), std::string::npos);
}

// -- OBS-022: the animated LOADING placeholder ------------------------------

TEST(AnimatedLoading, DefaultPlaceholderIsStaticAndByteIdentical) {
    TextView view(config("notes"));
    EXPECT_FALSE(view.animated_loading());
    EXPECT_EQ(view.spinner(), kDefaultSpinnerName);
    view.set_presentation_state(PresentationState::Loading);
    EXPECT_EQ(view.loading_phase(), 0);
    EXPECT_FALSE(view.loading_armed());
    EXPECT_EQ(view.presentation().placeholder_text(), kLoadingPlaceholder);

    // The default configuration renders the shipped static placeholder
    // byte-for-byte: no frame prefix, no tick, no timer.
    EXPECT_EQ(widget_row(view, 16), placeholder_row(16));
    Canvas canvas(Size{16, 1});
    Painter first_painter(canvas, Rect{0, 0, 16, 1});
    view.paint(first_painter);
    Canvas second(Size{16, 1});
    Painter second_painter(second, Rect{0, 0, 16, 1});
    view.paint(second_painter);
    EXPECT_EQ(canvas.cell(Point{0, 0}).grapheme,
             second.cell(Point{0, 0}).grapheme);

    ASSERT_TRUE(view.set_animated_loading(true));
    const std::string animated = widget_row(view, 16);
    EXPECT_EQ(animated.substr(0, 3), std::string(kDots[0]));
    EXPECT_EQ(animated.find(kLoadingPlaceholder), std::string::npos);
}

TEST(AnimatedLoading, AdvancesOnlyOnScopedSchedulerTicks) {
    auto owner = std::make_unique<TextView>(config("notes"));
    TextView* view = owner.get();
    ASSERT_TRUE(view->set_animated_loading(true));
    view->set_presentation_state(PresentationState::Loading);

    LoadingHarness harness;
    TextView& mounted =
        static_cast<TextView&>(harness.mount(std::move(owner)));

    EXPECT_TRUE(mounted.loading_armed());
    EXPECT_EQ(mounted.loading_phase(), 0);
    EXPECT_EQ(widget_row(mounted, 16).substr(0, 3), std::string(kDots[0]));

    // Rendering again without a tick changes nothing.
    const std::string first = widget_row(mounted, 16);
    EXPECT_EQ(widget_row(mounted, 16), first);

    for (int index = 1; index < 10; ++index) {
        harness.clock.advance_ms(kSpinnerTickMs);
        ASSERT_EQ(harness.scheduler.run_due(), 1u) << index;
        harness.queue.drain();
        EXPECT_EQ(mounted.loading_phase(), index);
        EXPECT_EQ(widget_row(mounted, 16).substr(0, 3),
                  std::string(kDots[index]));
    }

    harness.clock.advance_ms(kSpinnerTickMs);
    ASSERT_EQ(harness.scheduler.run_due(), 1u);
    harness.queue.drain();
    EXPECT_EQ(mounted.loading_phase(), 0); // wrapped: 10 frames x stride 1
    EXPECT_EQ(widget_row(mounted, 16).substr(0, 3), std::string(kDots[0]));

    // Opting out cancels the timer and resets the phase.
    ASSERT_TRUE(mounted.set_animated_loading(false));
    EXPECT_FALSE(mounted.loading_armed());
    EXPECT_EQ(mounted.loading_phase(), 0);
    EXPECT_EQ(widget_row(mounted, 16).substr(0, 10),
              std::string(kLoadingPlaceholder));

    // Suspending stops the ticks; resuming re-arms them.
    ASSERT_TRUE(mounted.set_animated_loading(true));
    harness.queue.drain();
    EXPECT_TRUE(mounted.loading_armed());
    harness.tree->suspend_all();
    harness.queue.drain();
    EXPECT_FALSE(mounted.loading_armed());
    harness.tree->resume_all();
    harness.queue.drain();
    EXPECT_TRUE(mounted.loading_armed());
}

TEST(AnimatedLoading, ReducedMotionRendersFrameZeroStaticallyAllSites) {
    // Site 1: the DataWidget placeholder slot.
    auto view_owner = std::make_unique<TextView>(config("notes"));
    TextView* view = view_owner.get();
    ASSERT_TRUE(view->set_animated_loading(true));
    view->set_presentation_state(PresentationState::Loading);

    LoadingHarness harness;
    TextView& view_site =
        static_cast<TextView&>(harness.mount(std::move(view_owner), true));
    EXPECT_FALSE(view_site.loading_armed());
    for (int i = 0; i < 3; ++i) {
        harness.clock.advance_ms(kSpinnerTickMs);
        harness.scheduler.run_due();
        harness.queue.drain();
    }
    EXPECT_EQ(view_site.loading_phase(), 0);
    EXPECT_EQ(widget_row(view_site, 16).substr(0, 3), std::string(kDots[0]));

    // A mid-animation edge self-heals: the timer re-arms, advances, then a
    // reduced-motion edge cancels it and frame 0 renders statically.
    harness.scheduler.set_reduced_motion(false);
    harness.queue.drain();
    EXPECT_TRUE(view_site.loading_armed());
    harness.clock.advance_ms(kSpinnerTickMs);
    harness.scheduler.run_due();
    harness.queue.drain();
    harness.clock.advance_ms(kSpinnerTickMs);
    harness.scheduler.run_due();
    harness.queue.drain();
    EXPECT_EQ(view_site.loading_phase(), 2);
    harness.scheduler.set_reduced_motion(true);
    harness.queue.drain();
    EXPECT_FALSE(view_site.loading_armed());
    EXPECT_EQ(widget_row(view_site, 16).substr(0, 3), std::string(kDots[0]));

    // Site 2: the StatusBar busy field.
    auto status_owner = std::make_unique<StatusBar>(config("status"));
    status_owner->set_fields(nlohmann::json::array(
        {{{"id", "busy"}, {"text", "Sync"}, {"state", "loading"}}}));
    ASSERT_TRUE(status_owner->set_animated_loading(true));
    StatusBar& status =
        static_cast<StatusBar&>(harness.mount(std::move(status_owner), true));
    EXPECT_EQ(widget_row(status, 24).substr(0, 8),
              std::string(kDots[0]) + " Sync");

    // Site 3: the container overlay.
    auto box_owner = std::make_unique<Stack>(config("busy-box"));
    ASSERT_TRUE(box_owner->set_loading(true));
    auto content_owner = std::make_unique<Label>(config("content"));
    content_owner->set_text("Ready");
    Label* content = content_owner.get();
    box_owner->add_child(std::move(content_owner));
    Stack& box =
        static_cast<Stack&>(harness.mount(std::move(box_owner), true));
    EXPECT_EQ(widget_row(box, 24, 3).substr(0, 14),
              std::string(kDots[0]) + " " + kLoadingPlaceholder);
    EXPECT_EQ(content->text(), "Ready");
    EXPECT_TRUE(content->mounted());
}

TEST(AnimatedLoading, UnregisteredSpinnerNameRejectedAtConfigTime) {
    TextView view(config("notes"));
    std::string message;
    try {
        view.set_spinner("never-registered");
    } catch (const PropertyError& error) {
        message = error.what();
    }
    EXPECT_NE(message.find("no registered spinner named"),
             std::string::npos)
        << message;
    EXPECT_EQ(view.spinner(), kDefaultSpinnerName);

    StatusBar status(config("status"));
    message.clear();
    try {
        status.set_spinner("never-registered");
    } catch (const PropertyError& error) {
        message = error.what();
    }
    EXPECT_NE(message.find("status-bar.spinner"), std::string::npos)
        << message;

    Stack box(config("box"));
    message.clear();
    try {
        box.set_spinner("never-registered");
    } catch (const PropertyError& error) {
        message = error.what();
    }
    EXPECT_NE(message.find("container.spinner"), std::string::npos)
        << message;
}

// -- AVUI-OBS-023: the StatusBar busy field --------------------------------------

TEST(StatusBarBusyField, ComposesFrameAndAnnouncesLoading) {
    auto owner = std::make_unique<StatusBar>(config("status"));
    StatusBar* status = owner.get();
    status->set_fields(nlohmann::json::array(
        {{{"id", "busy"}, {"text", "Sync"}, {"state", "loading"}},
         {{"id", "mode"}, {"text", "ready"}}}));
    ASSERT_TRUE(status->set_animated_loading(true));

    LoadingHarness harness;
    StatusBar& mounted =
        static_cast<StatusBar&>(harness.mount(std::move(owner)));

    // Field 0 is AUTO width (the static "loading…" measures 8 cells);
    // the separator follows the slot and field 1 ("ready") starts after
    // it: glyph + " Sync" (bytes 0-9), separator (byte 10), "ready"
    // (bytes 11-15).
    const std::string row = widget_row(mounted, 24);
    EXPECT_EQ(row.substr(0, 10), std::string(kDots[0]) + " Sync  ");
    EXPECT_EQ(row.substr(11, 5), "ready");

    harness.clock.advance_ms(kSpinnerTickMs);
    ASSERT_EQ(harness.scheduler.run_due(), 1u);
    harness.queue.drain();
    const std::string advanced = widget_row(mounted, 24);
    EXPECT_EQ(advanced.substr(0, 10), std::string(kDots[1]) + " Sync  ");
    EXPECT_EQ(advanced.substr(11, 5), "ready");

    const nlohmann::json inspected = mounted.inspect();
    const nlohmann::json& fields = inspected["status_bar"]["fields"];
    // The display text stays the static placeholder — never the glyph.
    EXPECT_EQ(fields[0]["display"], kLoadingPlaceholder);
    EXPECT_EQ(fields[0]["presentation_state"], "loading");
    EXPECT_EQ(fields[1]["display"], "ready");
    const nlohmann::json& accessibility = inspected["accessibility"];
    EXPECT_EQ(accessibility["role"], "status");
    // The announcement is "loading" plus the field text — the frame
    // glyph never reaches the a11y tree.
    EXPECT_EQ(accessibility["fields"][0]["announced"], "loading Sync");
    EXPECT_TRUE(accessibility["fields"][1].find("announced") ==
                accessibility["fields"][1].end());

    // Default (non-animated) render keeps the shipped static text.
    StatusBar plain(config("plain"));
    plain.set_fields(nlohmann::json::array(
        {{{"id", "busy"}, {"text", "Sync"}, {"state", "loading"}}}));
    EXPECT_EQ(widget_row(plain, 24).substr(0, 10),
              std::string(kLoadingPlaceholder));
}

TEST(StatusBarBusyField, WidthsAndOverflowAreInvariantToAnimation) {
    const nlohmann::json fields = nlohmann::json::array(
        {{{"id", "busy"}, {"text", "Sync"}, {"state", "loading"},
          {"width", 10}},
         {{"id", "tail"},
          {"text", "a very long trailing status message"},
          {"width", "flex"}}});

    LoadingHarness static_harness;
    auto static_owner = std::make_unique<StatusBar>(config("status-false"));
    static_owner->set_fields(fields);
    StatusBar& static_bar =
        static_cast<StatusBar&>(static_harness.mount(std::move(static_owner)));

    LoadingHarness animated_harness;
    auto animated_owner =
        std::make_unique<StatusBar>(config("status-true"));
    animated_owner->set_fields(fields);
    ASSERT_TRUE(animated_owner->set_animated_loading(true));
    StatusBar& animated_bar = static_cast<StatusBar&>(
        animated_harness.mount(std::move(animated_owner)));

    // Width resolution is computed from the static field text, so the
    // two bars allocate identical slots and measure identically.
    layout::LayoutContext layout;
    const Size static_size = static_bar.measure(layout, Size{40, 2});
    const Size animated_size = animated_bar.measure(layout, Size{40, 2});
    EXPECT_EQ(static_size.width, animated_size.width);
    EXPECT_EQ(static_size.height, animated_size.height);

    const std::string static_row = widget_row(static_bar, 40);
    const std::string animated_row = widget_row(animated_bar, 40);
    // The separator and the non-LOADING field render byte-identically in
    // both twins (busy slot bytes 0-11, separator at 12, tail after)…
    EXPECT_EQ(static_row.substr(12), animated_row.substr(12));
    // …while the busy slot alone carries the frame.
    EXPECT_EQ(static_row.substr(0, 12),
              std::string(kLoadingPlaceholder) + "  ");
    EXPECT_EQ(animated_row.substr(0, 12),
              std::string(kDots[0]) + " Sync    ");
}

// -- WID-056: the container overlay -----------------------------------------

TEST(ContainerOverlay, CoversChildrenWithoutInputInterference) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler{clock, queue};
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    WidgetTree tree(tree_config);

    auto box_owner = std::make_unique<Stack>(config("busy-box"));
    ASSERT_TRUE(box_owner->set_loading(true));
    Stack* box = box_owner.get();
    auto action_owner = std::make_unique<Button>(config("action"));
    action_owner->set_text("Run");
    Button* action = action_owner.get();
    box->add_child(std::move(action_owner));

    tree.mount_root(std::move(box_owner));
    queue.drain();

    const std::string overlaid = widget_row(*box, 40, 3);
    // The overlay marker covers the live child row…
    EXPECT_EQ(overlaid.substr(0, 14),
              std::string(kDots[0]) + " " + kLoadingPlaceholder);

    // …but the children stay mounted and unmutated, and input at the
    // covered cell still reaches the child (the overlay is paint-only).
    EXPECT_EQ(box->child_count(), 1u);
    EXPECT_TRUE(action->mounted());
    EXPECT_EQ(action->text(), "Run");
    ASSERT_NE(events::hit_test({box}, Point{0, 0}).target, nullptr);
    EXPECT_EQ(events::hit_test({box}, Point{0, 0}).target->id(), "action");

    // Default off: byte-identical to the pre-overlay render.
    ASSERT_TRUE(box->set_loading(false));
    const std::string restored = widget_row(*box, 40, 3);
    EXPECT_EQ(restored.find("loading"), std::string::npos);
    EXPECT_EQ(restored.substr(0, 5), "[Run]");
}

// -- AVUI-OBS-024: composition, no new family -------------------------------------

TEST(BusyDisplays, ComposeWithoutANewSpinnerFamily) {
    WidgetRegistry registry;
    const RegistrationResult result = register_builtin_widgets(registry);
    ASSERT_TRUE(result.ok) << result.diagnostic;
    const std::vector<std::string> names = builtin_widget_names();
    ASSERT_FALSE(names.empty());
    // The three OBS-024 compositions are existing registered surfaces…
    EXPECT_NE(std::find(names.begin(), names.end(), "status-bar"),
              names.end());
    EXPECT_NE(std::find(names.begin(), names.end(), "progress-bar"),
              names.end());
    EXPECT_NE(std::find(names.begin(), names.end(), "stack"), names.end());
    // …and no spinner widget family was minted for them.
    for (const std::string& name : names) {
        std::string lower;
        for (char ch : name) {
            lower += static_cast<char>(
                std::tolower(static_cast<unsigned char>(ch)));
        }
        EXPECT_EQ(lower.find("spinner"), std::string::npos) << name;
    }
}

} // namespace
} // namespace avui::widgets::test
