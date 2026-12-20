// Transition engine: scheduler-driven interpolation, motion degradation,
// and shared-corpus byte parity (AVUI-RUN-045/046).
#include <gtest/gtest.h>

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <limits>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/runtime/application.hpp>
#include <avui/runtime/easing.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/transition.hpp>

namespace {

using nlohmann::json;

struct Fixture {
    avui::VirtualClock clock;
    avui::Queue queue;
    avui::Scheduler scheduler{clock, queue};
    avui::TransitionEngine engine{scheduler};

    // Pump due timers into the queue and execute one drain cycle.
    std::size_t pump() {
        scheduler.run_due();
        return queue.drain();
    }
};

// Test double: records every attribute write with its monotonic timestamp.
class RecordingTarget : public avui::TransitionTarget {
public:
    explicit RecordingTarget(avui::Clock& clock) : clock_(clock) {}

    void write_transition_attribute(std::string_view,
                                  double value) override {
        writes_.emplace_back(clock_.now_ms(), value);
    }

    const std::vector<std::pair<std::int64_t, double>>& writes() const {
        return writes_;
    }

private:
    avui::Clock& clock_;
    std::vector<std::pair<std::int64_t, double>> writes_;
};

// A target whose writes always fail.
class ThrowingTarget : public avui::TransitionTarget {
public:
    void write_transition_attribute(std::string_view, double) override {
        throw std::runtime_error("write failed");
    }
};

// Python f"{value:.9f}" with -0.0 normalized to 0.0; the same host
// libc formats both runtimes, so the strings match byte for byte.
std::string format9(double value) {
    if (value == 0.0) {
        value = 0.0;
    }
    char buffer[64];
    std::snprintf(buffer, sizeof buffer, "%.9f", value);
    return buffer;
}

std::vector<json> read_jsonl(const std::string& directory,
                            const std::string& file_name) {
    std::ifstream input(directory + "/" + file_name);
    std::vector<json> records;
    std::string line;
    while (std::getline(input, line)) {
        if (!line.empty()) {
            records.push_back(json::parse(line));
        }
    }
    return records;
}

avui::MotionLevel motion_level_from_string(const std::string& text) {
    if (text == "none") {
        return avui::MotionLevel::None;
    }
    if (text == "basic") {
        return avui::MotionLevel::Basic;
    }
    if (text == "full") {
        return avui::MotionLevel::Full;
    }
    throw std::invalid_argument("unknown motion level: " + text);
}

TEST(Transition, EasingCorpusReplaysByteIdentically) {
    const auto records =
        read_jsonl(AVUI_RUNTIME_EASING_DATA_DIR, "easing_corpus.jsonl");
    ASSERT_EQ(records.size(), avui::kEasingCount);
    for (std::size_t i = 0; i < records.size(); ++i) {
        const auto easing = static_cast<avui::Easing>(i);
        const json& record = records[i];
        const std::string key = record.at("easing").get<std::string>();
        ASSERT_EQ(key, std::string(avui::to_string(easing))) << i;
        avui::Easing parsed{};
        ASSERT_TRUE(avui::easing_from_string(key, parsed));
        ASSERT_EQ(parsed, easing);
        ASSERT_TRUE(record.at("samples").is_array());
        ASSERT_EQ(record.at("samples").size(), 21u);
        for (int k = 0; k < 21; ++k) {
            const double value = avui::apply_easing(easing, k / 20.0);
            EXPECT_EQ(format9(value),
                      record.at("samples").at(k).get<std::string>())
                << key << " sample " << k;
        }
    }
}

TEST(Transition, EasingClampsOutOfRangeProgress) {
    EXPECT_DOUBLE_EQ(avui::apply_easing(avui::Easing::Linear, -1.0), 0.0);
    EXPECT_DOUBLE_EQ(avui::apply_easing(avui::Easing::Linear, 2.0), 1.0);
    EXPECT_DOUBLE_EQ(avui::apply_easing(avui::Easing::InCubic, -0.5), 0.0);
    EXPECT_DOUBLE_EQ(avui::apply_easing(avui::Easing::OutCubic, 1.5), 1.0);
    EXPECT_DOUBLE_EQ(avui::apply_easing(avui::Easing::InOutCubic, 0.5), 0.5);
}

TEST(Transition, SpecValidationRejectsBadFields) {
    Fixture f;
    RecordingTarget target(f.clock);

    EXPECT_THROW(
        (void)avui::TransitionSpec(target, "", 0.0, 1.0, 100),
        std::invalid_argument);
    EXPECT_THROW((void)avui::TransitionSpec(
                    target, std::string(65, 'a'), 0.0, 1.0, 100),
                std::invalid_argument);
    EXPECT_THROW((void)avui::TransitionSpec(
                    target, std::string("bad\0attr", 8), 0.0, 1.0, 100),
                std::invalid_argument);
    EXPECT_THROW(
        (void)avui::TransitionSpec(target, "value", std::nan(""), 1.0,
                                    100),
        std::invalid_argument);
    EXPECT_THROW((void)avui::TransitionSpec(
                    target, "value", 0.0,
                    std::numeric_limits<double>::infinity(), 100),
                std::invalid_argument);
    EXPECT_THROW(
        (void)avui::TransitionSpec(target, "value", 0.0, 1.0, -1),
        std::invalid_argument);
    EXPECT_THROW((void)avui::TransitionSpec(
                    target, "value", 0.0, 1.0, 100,
                    static_cast<avui::Easing>(200)),
                std::invalid_argument);

    // A valid spec copies but never assigns.
    const avui::TransitionSpec ok(target, "value", 0.0, 1.0, 100);
    const avui::TransitionSpec copy(ok);
    EXPECT_EQ(&copy.target(), &target);
    EXPECT_EQ(copy.attribute(), "value");
    EXPECT_EQ(copy.duration_ms(), 100);
}

TEST(Transition, FullMotionInterpolatesAndCompletesWithExactEnd) {
    Fixture f;
    RecordingTarget target(f.clock);
    int completed = 0;
    const avui::TransitionSpec spec(target, "value", 0.0, 100.0, 150,
                                   avui::Easing::InOutCubic,
                                   [&] { ++completed; });
    const auto handle = f.engine.start(spec);
    EXPECT_FALSE(handle.finished());
    EXPECT_EQ(f.engine.active_count(), 1u);

    for (int tick = 1; tick <= 9; ++tick) {
        f.clock.advance_ms(16);
        f.pump();
        ASSERT_EQ(target.writes().size(), static_cast<std::size_t>(tick));
    }
    // Tick 10 (160 ms) passes the deadline: the exact end value lands.
    f.clock.advance_ms(16);
    f.pump();
    EXPECT_EQ(target.writes().size(), 10u);
    EXPECT_DOUBLE_EQ(target.writes().back().second, 100.0);
    EXPECT_TRUE(handle.finished());
    EXPECT_EQ(f.engine.active_count(), 0u);
    EXPECT_EQ(completed, 1);
    EXPECT_EQ(f.engine.completion_count(), 1u);
    // The engine idles: its repeating tick is released.
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
}

TEST(Transition, NoneMotionSnapsToEndAtFirstTick) {
    Fixture f;
    f.scheduler.set_reduced_motion(avui::MotionLevel::None);
    RecordingTarget target(f.clock);
    int completed = 0;
    const avui::TransitionSpec spec(target, "value", 0.0, 100.0, 150,
                                   avui::Easing::InOutCubic,
                                   [&] { ++completed; });
    const auto handle = f.engine.start(spec);
    f.clock.advance_ms(16);
    f.pump();
    ASSERT_EQ(target.writes().size(), 1u);
    EXPECT_DOUBLE_EQ(target.writes().front().second, 100.0);
    EXPECT_TRUE(handle.finished());
    EXPECT_EQ(completed, 1);
    EXPECT_EQ(f.engine.active_count(), 0u);
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
}

TEST(Transition, BasicMotionStillInterpolates) {
    Fixture f;
    f.scheduler.set_reduced_motion(avui::MotionLevel::Basic);
    RecordingTarget target(f.clock);
    int completed = 0;
    const avui::TransitionSpec spec(target, "value", 0.0, 100.0, 96,
                                   avui::Easing::Linear,
                                   [&] { ++completed; });
    const auto handle = f.engine.start(spec);
    for (int tick = 1; tick <= 6; ++tick) {
        f.clock.advance_ms(16);
        f.pump();
    }
    ASSERT_EQ(target.writes().size(), 6u);
    EXPECT_DOUBLE_EQ(target.writes()[2].second, 50.0); // 48/96 is exact
    EXPECT_DOUBLE_EQ(target.writes().back().second, 100.0);
    EXPECT_TRUE(handle.finished());
    EXPECT_EQ(completed, 1);
}

TEST(Transition, CancelWritesEndAndFiresCompletionOnce) {
    Fixture f;
    RecordingTarget target(f.clock);
    int completed = 0;
    const avui::TransitionSpec spec(target, "value", 0.0, 100.0, 150,
                                   avui::Easing::InOutCubic,
                                   [&] { ++completed; });
    const auto handle = f.engine.start(spec);
    for (int tick = 0; tick < 3; ++tick) {
        f.clock.advance_ms(16);
        f.pump();
    }
    ASSERT_EQ(target.writes().size(), 3u);

    handle.cancel();
    ASSERT_EQ(target.writes().size(), 4u);
    EXPECT_DOUBLE_EQ(target.writes().back().second, 100.0);
    EXPECT_TRUE(handle.finished());
    EXPECT_EQ(completed, 1);
    EXPECT_EQ(f.engine.active_count(), 0u);

    // Repeated cancels and further ticks add nothing.
    handle.cancel();
    f.clock.advance_ms(64);
    f.pump();
    EXPECT_EQ(target.writes().size(), 4u);
    EXPECT_EQ(completed, 1);
    EXPECT_EQ(f.engine.completion_count(), 1u);
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
}

TEST(Transition, CapacityRefusesWithTypedErrorAndCounters) {
    Fixture f;
    RecordingTarget target(f.clock);
    const avui::TransitionSpec spec(target, "value", 0.0, 100.0, 1000);
    std::vector<avui::TransitionHandle> handles;
    handles.reserve(65);
    for (std::size_t i = 0; i < 64; ++i) {
        handles.push_back(f.engine.start(spec));
    }
    EXPECT_EQ(f.engine.active_count(), 64u);
    EXPECT_EQ(f.engine.overflow_count(), 0u);

    // AVUI-PLG-025. Repeat the refusal before inspecting the live state.
    for (int attempt = 0; attempt < 2; ++attempt) {
        try {
            (void)f.engine.start(spec);
            ADD_FAILURE() << "expected TransitionCapacityError";
        } catch (const avui::TransitionCapacityError& error) {
            EXPECT_EQ(std::string(error.code()),
                      "runtime.transition_capacity_exhausted");
            EXPECT_TRUE(error.retry_safe());
            EXPECT_EQ(error.context().at("active"), 64);
            EXPECT_EQ(error.context().at("ceiling"), 64);
        }
    }
    EXPECT_EQ(f.engine.overflow_count(), 2u);
    EXPECT_EQ(f.engine.active_count(), 64u);

    handles.front().cancel();
    EXPECT_EQ(f.engine.active_count(), 63u);
    (void)f.engine.start(spec);
    EXPECT_EQ(f.engine.active_count(), 64u);
    EXPECT_EQ(f.engine.overflow_count(), 2u);
}

TEST(Transition, ScopeTeardownFinishesSilently) {
    Fixture f;
    avui::Scope scope(avui::ScopeKind::View, "silent-view");
    RecordingTarget target(f.clock);
    int completed = 0;
    const avui::TransitionSpec spec(target, "value", 0.0, 100.0, 150,
                                   avui::Easing::InOutCubic,
                                   [&] { ++completed; });
    const auto handle = f.engine.start(spec, &scope);
    f.clock.advance_ms(16);
    f.pump();
    ASSERT_EQ(target.writes().size(), 1u);

    scope.teardown();

    // Silent finish: no terminal write, no completion hook.
    EXPECT_TRUE(handle.finished());
    EXPECT_EQ(f.engine.active_count(), 0u);
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
    EXPECT_EQ(target.writes().size(), 1u);
    EXPECT_EQ(completed, 0);
    EXPECT_EQ(f.engine.completion_count(), 0u);
    f.clock.advance_ms(64);
    f.pump();
    EXPECT_EQ(target.writes().size(), 1u);
}

TEST(Transition, DefaultScopeTeardownReleasesTickAndSilences) {
    Fixture f;
    RecordingTarget target(f.clock);
    int completed = 0;
    const avui::TransitionSpec spec(target, "value", 0.0, 100.0, 1000,
                                   avui::Easing::Linear,
                                   [&] { ++completed; });
    const auto handle = f.engine.start(spec); // engine's default scope
    ASSERT_EQ(f.scheduler.pending_count(), 1u); // the shared tick

    f.engine.default_scope().teardown();

    EXPECT_TRUE(handle.finished());
    EXPECT_EQ(f.engine.active_count(), 0u);
    EXPECT_EQ(f.scheduler.pending_count(), 0u);
    EXPECT_EQ(completed, 0);
    EXPECT_EQ(f.engine.completion_count(), 0u);
}

TEST(Transition, WriteErrorsAreCountedNotFatal) {
    Fixture f;
    ThrowingTarget target;
    int completed = 0;
    const avui::TransitionSpec spec(target, "value", 0.0, 100.0, 32,
                                   avui::Easing::Linear,
                                   [&] { ++completed; });
    const auto handle = f.engine.start(spec);
    for (int tick = 0; tick < 2; ++tick) {
        f.clock.advance_ms(16);
        f.pump();
    }
    // The interpolated write and the terminal write both raised, but the
    // transition still completes and fires on_complete.
    EXPECT_EQ(f.engine.write_error_count(), 2u);
    EXPECT_TRUE(handle.finished());
    EXPECT_EQ(completed, 1);
    EXPECT_EQ(f.engine.completion_count(), 1u);
    EXPECT_EQ(f.engine.active_count(), 0u);
}

TEST(Transition, CallbackErrorsAreCountedButCompletionStillCounts) {
    Fixture f;
    RecordingTarget target(f.clock);
    int completions = 0;
    const avui::TransitionSpec spec(
        target, "value", 0.0, 100.0, 16, avui::Easing::Linear,
        [&] { ++completions; throw std::runtime_error("hook failed"); });
    const auto handle = f.engine.start(spec);
    f.clock.advance_ms(16);
    f.pump(); // the hook raised inside the tick and was contained

    EXPECT_EQ(completions, 1);
    EXPECT_EQ(f.engine.completion_count(), 1u);
    EXPECT_EQ(f.engine.callback_error_count(), 1u);
    EXPECT_TRUE(handle.finished());
    ASSERT_EQ(target.writes().size(), 1u);
    EXPECT_DOUBLE_EQ(target.writes().back().second, 100.0);
}

TEST(Transition, GoldenTracesReplayByteIdentically) {
    const auto records =
        read_jsonl(AVUI_TRANSITION_GOLDEN_DIR, "transition_trace.jsonl");
    ASSERT_EQ(records.size(), 5u);

    for (const json& golden : records) {
        const std::string scenario =
            golden.at("scenario").get<std::string>();
        avui::VirtualClock clock;
        avui::Queue queue;
        avui::Scheduler scheduler{clock, queue};
        scheduler.set_reduced_motion(motion_level_from_string(
            golden.at("motion_level").get<std::string>()));
        avui::TransitionEngine engine{scheduler};
        RecordingTarget target(clock);
        int completions = 0;
        avui::Easing easing{};
        ASSERT_TRUE(avui::easing_from_string(
            golden.at("easing").get<std::string>(), easing));
        const avui::TransitionSpec spec(
            target, "value", golden.at("start").get<double>(),
            golden.at("end").get<double>(),
            golden.at("duration_ms").get<std::int64_t>(), easing,
            [&] { ++completions; });
        const auto handle = engine.start(spec);

        struct Event {
            std::int64_t elapsed_ms;
            std::string value;
            bool completed = false;
        };
        std::vector<Event> events;
        const std::int64_t tick_ms =
            golden.at("tick_ms").get<std::int64_t>();
        const auto cancel_after = golden.find("cancel_after_ticks");
        int step = 0;
        while (!handle.finished() && step < 64) {
            ++step;
            const std::size_t before = target.writes().size();
            clock.advance_ms(tick_ms);
            scheduler.run_due();
            queue.drain();
            if (cancel_after != golden.end() &&
                step == cancel_after->get<int>()) {
                handle.cancel();
            }
            for (std::size_t i = before; i < target.writes().size(); ++i) {
                events.push_back({target.writes()[i].first,
                                 format9(target.writes()[i].second),
                                 false});
            }
        }
        if (!events.empty()) {
            events.back().completed = true;
        }

        ASSERT_EQ(events.size(), golden.at("events").size()) << scenario;
        EXPECT_EQ(completions, golden.at("on_complete_count").get<int>())
            << scenario;
        for (std::size_t i = 0; i < events.size(); ++i) {
            const json& expected = golden.at("events").at(i);
            EXPECT_EQ(events[i].elapsed_ms,
                      expected.at("elapsed_ms").get<std::int64_t>())
                << scenario << " event " << i;
            EXPECT_EQ(events[i].value,
                      expected.at("value").get<std::string>())
                << scenario << " event " << i;
            EXPECT_EQ(events[i].completed,
                      expected.at("completed").get<bool>())
                << scenario << " event " << i;
        }
    }
}

TEST(Transition, ApplicationExposesEngineOverRootScope) {
    avui::VirtualClock clock;
    avui::Application app("transition-smoke", clock);
    RecordingTarget target(clock);
    int completed = 0;
    const avui::TransitionSpec spec(target, "value", 0.0, 100.0, 32,
                                   avui::Easing::Linear,
                                   [&] { ++completed; });
    auto& engine = app.transitions();
    const auto handle = engine.start(spec);
    EXPECT_FALSE(handle.finished());
    EXPECT_EQ(engine.active_count(), 1u);

    clock.advance_ms(16);
    app.drain_once();
    clock.advance_ms(16);
    app.drain_once();
    EXPECT_TRUE(handle.finished());
    EXPECT_EQ(completed, 1);
    EXPECT_DOUBLE_EQ(target.writes().back().second, 100.0);
    EXPECT_EQ(app.scheduler().pending_count(), 0u); // tick released
}

} // namespace
