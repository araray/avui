// Event observation tap (AVUI-TEST-044): observe_events attaches a ring
// tap at the session's event-handler seam that records every dispatched
// event as a default-policy-redacted Schema 5.3 record while forwarding
// to the previously installed handler, so observation never changes
// runtime behavior. The ring evicts the oldest record on overflow and
// counts it; the census json reports {capacity, captured, observed,
// overflow}; close() is idempotent and restores the previous handler.
//
// Targets the avui::testing/observe.hpp contract: avui::testing::
// EventTap (capacity() / open() / observe() / events() /
// observed_count() / overflow_count() / to_json() / close(), default
// capacity 4096) plus avui::testing::observe_events(RuntimeSession&,
// std::size_t). Records are redacted with the same default policy the
// application recorder applies before retention (AVUI-DAT-040).
#include <gtest/gtest.h>

#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/session.hpp>
#include <avui/testing/observe.hpp>

namespace {

class TextRoot final : public avui::render::Paintable {
public:
    avui::Size measure(avui::Size available) override { return available; }
    void arrange(avui::Rect final_rect) override { rect_ = final_rect; }
    void paint(avui::Painter& painter) const override {
        painter.write_text(rect_.origin, text, avui::Style{});
    }

    std::string text = "ready";

private:
    avui::Rect rect_;
};

struct Fixture {
    avui::VirtualClock clock;
    avui::Application app{"runtime", clock};
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{avui::Size{20, 5}, "test", 32}};
    avui::render::FramePipeline pipeline{backend, clock};
    TextRoot root;

    Fixture() { pipeline.mount_ref("root", &root); }
};

avui::Event make_event(std::uint64_t seq) {
    avui::Event event;
    event.type = "input.text";
    event.seq = seq;
    event.ts_ms = static_cast<std::int64_t>(seq);
    event.source = "backend:headless";
    event.payload = {{"index", seq}, {"note", "plain text"}};
    event.trace_id = "trace-1";
    return event;
}

TEST(EventTap, DefaultCapacityAndCensusReportZeroCounts) {
    avui::testing::EventTap tap;
    EXPECT_EQ(tap.capacity(), 4096u);
    EXPECT_TRUE(tap.open());
    const nlohmann::json census = tap.to_json();
    EXPECT_EQ(census.at("capacity").get<std::size_t>(), 4096u);
    EXPECT_EQ(census.at("captured").get<std::uint64_t>(), 0u);
    EXPECT_EQ(census.at("observed").get<std::uint64_t>(), 0u);
    EXPECT_EQ(census.at("overflow").get<std::uint64_t>(), 0u);
}

TEST(EventTap, RingEvictionKeepsNewestRecordsAndCountsOverflow) {
    avui::testing::EventTap tap{4};
    for (std::uint64_t seq = 1; seq <= 6; ++seq) {
        tap.observe(make_event(seq));
    }
    ASSERT_EQ(tap.events().size(), 4u);
    EXPECT_EQ(tap.events().front().at("seq").get<std::uint64_t>(), 3u);
    EXPECT_EQ(tap.events().back().at("seq").get<std::uint64_t>(), 6u);
    EXPECT_EQ(tap.observed_count(), 6u);
    EXPECT_EQ(tap.overflow_count(), 2u);
    const nlohmann::json census = tap.to_json();
    EXPECT_EQ(census.at("captured").get<std::uint64_t>(), 4u);
    EXPECT_EQ(census.at("observed").get<std::uint64_t>(), 6u);
    EXPECT_EQ(census.at("overflow").get<std::uint64_t>(), 2u);
}

TEST(EventTap, ZeroCapacityIsRejected) {
    EXPECT_THROW((avui::testing::EventTap{0}), std::invalid_argument);
}

TEST(EventTap, RecordsAreRedactedWithTheDefaultPolicy) {
    avui::testing::EventTap tap;
    avui::Event event = make_event(1);
    event.payload = {{"token", "leaked-secret"}, {"note", "plain text"}};
    tap.observe(event);
    ASSERT_EQ(tap.events().size(), 1u);
    const nlohmann::json& record = tap.events().front();
    EXPECT_STREQ(record.at("payload").at("token").get<std::string>().c_str(),
                  "***REDACTED***");
    EXPECT_STREQ(record.at("payload").at("note").get<std::string>().c_str(),
                  "plain text");
}

TEST(EventTap, RecordsAreSchema53JsonAndRoundTrip) {
    avui::testing::EventTap tap;
    tap.observe(make_event(7));
    ASSERT_EQ(tap.events().size(), 1u);
    const nlohmann::json record = tap.events().front();
    EXPECT_STREQ(record.at("$schema").get<std::string>().c_str(), "avui.event/v1");
    EXPECT_EQ(record.size(), 12u);
    const avui::Event restored = avui::Event::from_json(record);
    EXPECT_EQ(restored.to_json(), record);
}

TEST(ObserveEvents, AttachedTapRecordsAndForwardsWithoutBehaviorChange) {
    Fixture fixture;
    avui::RuntimeSession session{fixture.app, fixture.backend, fixture.pipeline};
    std::vector<std::string> delivered;
    session.set_event_handler([&](avui::Event& event) {
        delivered.push_back(event.type);
    });

    avui::testing::EventTap tap = avui::testing::observe_events(session);
    EXPECT_TRUE(tap.open());
    fixture.backend.push_event(make_event(1));
    avui::Event resized;
    resized.type = "view.resized";
    resized.source = "backend:headless";
    resized.phase = avui::EventPhase::Direct;
    resized.payload = {{"new", {{"width", 21}, {"height", 5}}}};
    fixture.backend.push_event(resized);
    session.start();
    const avui::RuntimeCycle cycle = session.run_cycle();
    EXPECT_EQ(cycle.backend_events, 2u);

    ASSERT_EQ(tap.events().size(), 2u);
    EXPECT_STREQ(tap.events().front().at("type").get<std::string>().c_str(),
                  "input.text");
    EXPECT_STREQ(tap.events().back().at("type").get<std::string>().c_str(),
                  "view.resized");
    EXPECT_EQ(tap.observed_count(), 2u);
    EXPECT_EQ(tap.overflow_count(), 0u);
    EXPECT_EQ(delivered, (std::vector<std::string>{"input.text", "view.resized"}));

    tap.close();
    EXPECT_FALSE(tap.open());
    fixture.backend.push_event(make_event(9));
    (void)session.run_cycle();
    ASSERT_EQ(delivered.size(), 3u); // the restored handler still receives
    EXPECT_EQ(tap.events().size(), 2u); // the closed tap captures nothing
    EXPECT_EQ(tap.observed_count(), 2u);
    tap.close(); // idempotent

    (void)session.request_shutdown("done");
    (void)session.run_cycle();
}

} // namespace
