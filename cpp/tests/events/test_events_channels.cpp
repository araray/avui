// Pub/sub channel tests (§5.6.9, AVUI-EVT-013, AVUI-TAG-012).
#include <gtest/gtest.h>

#include <string>
#include <vector>

#include <avui/events/channels.hpp>
#include <avui/runtime/scheduler.hpp>

#include "../tags/mock_node.hpp"

namespace avui::events::test {
namespace {

struct ChannelsFixture : ::testing::Test {
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter{[this] { return ++seq; }, clock, "test",
                         EventEmitterOrigin::Application};
    ChannelHub hub;
    Scope app_scope{ScopeKind::Application, "app"};
    tags::TypeRegistry types;
    tags::test::Fixture tree = tags::test::make_fixture();

    ChannelsFixture() {
        for (const char* t : {"View", "Label", "Table", "Button", "Dialog"}) {
            types.register_type(t);
        }
    }
};

TEST_F(ChannelsFixture, CombinedSelectorDelivery) {
    std::vector<std::string> delivered;
    // `user.metrics @ prod` — event pattern plus tag query over the origin
    // widget (AVUI-TAG-012).
    auto sub = hub.subscribe(
        app_scope, "user.metrics@prod", &types,
        [&delivered](const Event& e, const tags::TaggableNode* o) {
            delivered.push_back(e.type + "@" +
                                (o != nullptr ? std::string(o->id()) : "null"));
        });
    ASSERT_TRUE(sub.ok());

    const tags::TaggableNode* metrics = tree.find("metrics"); // tagged prod
    const tags::TaggableNode* footer = tree.find("footer");   // not prod

    EXPECT_EQ(hub.publish(emitter.emit("user.metrics", {{"v", 1}}), metrics),
              1u);
    EXPECT_EQ(hub.publish(emitter.emit("user.metrics"), footer),
              0u); // query fails
    EXPECT_EQ(hub.publish(emitter.emit("user.metrics"), nullptr),
              0u); // needs origin
    EXPECT_EQ(hub.publish(emitter.emit("user.other"), metrics),
              0u); // pattern fails

    ASSERT_EQ(delivered.size(), 1u);
    EXPECT_EQ(delivered[0], "user.metrics@metrics");
}

TEST_F(ChannelsFixture, GlobPatternsAndTypedChannels) {
    int provider_events = 0;
    auto sub = hub.subscribe(
        app_scope, "provider.*", &types,
        [&provider_events](const Event&, const tags::TaggableNode*) {
            ++provider_events;
        });
    ASSERT_TRUE(sub.ok());
    hub.publish(emitter.emit("provider.sample"), nullptr);
    hub.publish(emitter.emit("provider.state.changed"), nullptr);
    hub.publish(emitter.emit("timer.fired"), nullptr);
    EXPECT_EQ(provider_events, 2);
}

TEST_F(ChannelsFixture, KeyboardSubscriptionsRejected) {
    // D01:EVT-022: broadcast is never the path for focused keyboard input.
    for (const char* sel :
         {"input.key.pressed", "input.key.*", "input.*", "*"}) {
        auto sub =
            hub.subscribe(app_scope, sel, &types,
                          [](const Event&, const tags::TaggableNode*) {});
        EXPECT_FALSE(sub.ok()) << sel;
        ASSERT_FALSE(sub.diagnostics.empty()) << sel;
        EXPECT_EQ(sub.diagnostics[0].code, "channel.keyboard");
    }
    // And publishing keyboard events is refused outright.
    auto sub = hub.subscribe(app_scope, "user.*", &types,
                             [](const Event&, const tags::TaggableNode*) {});
    ASSERT_TRUE(sub.ok());
    EXPECT_EQ(
        hub.publish(emitter.emit("input.key.pressed", {{"key", "A"}}), nullptr),
        0u);
}

TEST_F(ChannelsFixture, SubscriptionsAreLifecycleScoped) {
    std::size_t delivered = 0;
    {
        Scope view{ScopeKind::View, "dashboard"};
        auto sub = hub.subscribe(
            view, "user.tick", &types,
            [&delivered](const Event&, const tags::TaggableNode*) {
                ++delivered;
            });
        ASSERT_TRUE(sub.ok());
        EXPECT_EQ(hub.subscriber_count(), 1u);
        hub.publish(emitter.emit("user.tick"), nullptr);
        EXPECT_EQ(delivered, 1u);
        view.teardown(); // scope teardown cancels (file 03 §4.4.2)
    }
    EXPECT_EQ(hub.subscriber_count(), 0u);
    EXPECT_EQ(hub.publish(emitter.emit("user.tick"), nullptr), 0u);
    EXPECT_EQ(delivered, 1u);
}

TEST_F(ChannelsFixture, CompileErrorsSurfaceAsDiagnostics) {
    auto sub = hub.subscribe(app_scope, "user.x@:bogus-state", &types,
                             [](const Event&, const tags::TaggableNode*) {});
    EXPECT_FALSE(sub.ok());
    EXPECT_FALSE(sub.diagnostics.empty());
}

TEST_F(ChannelsFixture, PublishRevalidatesMutatedEventPayloads) {
    Event event = emitter.emit("timer.fired", nlohmann::json::array());
    event.payload.push_back(nlohmann::json::binary({std::uint8_t{1}}));
    EXPECT_THROW(hub.publish(event, nullptr), EventError);
}

} // namespace
} // namespace avui::events::test
