// Normalized event record (Schema 5.3 `avui.event/v1`, AVUI-EVT-001/AVUI-EVT-002):
// taxonomy validation (Table 5.9, AVUI-EVT-003), canonical JSON round-trip,
// monotonic sequencing via EventEmitter under VirtualClock.
#include <gtest/gtest.h>

#include <fstream>
#include <limits>

#include <avui/runtime/event.hpp>

namespace {

using avui::Event;
using avui::EventEmitter;
using avui::EventEmitterOrigin;
using avui::EventError;
using avui::EventErrorKind;
using avui::EventPhase;
using avui::VirtualClock;

nlohmann::json conformance() {
    std::ifstream input(std::string(AVUI_EVENT_DATA_DIR) +
                        "/event_conformance.json");
    if (!input) {
        throw std::runtime_error("missing shared event conformance corpus");
    }
    return nlohmann::json::parse(input);
}

void apply_case(nlohmann::json& event, const nlohmann::json& test_case) {
    event.update(test_case.at("patch"));
    if (test_case.contains("remove")) {
        event.erase(test_case.at("remove").get<std::string>());
    }
}

TEST(BackendEvent, SharedTaxonomyCorpus) {
    const nlohmann::json corpus = conformance();
    for (const auto& type : corpus.at("valid_types")) {
        EXPECT_TRUE(avui::valid_event_type(type.get<std::string>())) << type;
    }
    for (const auto& type : corpus.at("invalid_types")) {
        EXPECT_FALSE(avui::valid_event_type(type.get<std::string>())) << type;
    }
}

TEST(BackendEvent, SharedSchemaCorpus) {
    const nlohmann::json corpus = conformance();
    for (const auto& test_case : corpus.at("valid_cases")) {
        nlohmann::json record = corpus.at("base");
        apply_case(record, test_case);
        Event event;
        ASSERT_NO_THROW(event = Event::from_json(record))
            << test_case.at("name");
        EXPECT_EQ(event.to_json(), record) << test_case.at("name");
        EXPECT_EQ(Event::deserialize(event.serialize()).to_json(), record)
            << test_case.at("name");
    }
    for (const auto& test_case : corpus.at("invalid_cases")) {
        nlohmann::json record = corpus.at("base");
        apply_case(record, test_case);
        EXPECT_THROW(Event::from_json(record), EventError)
            << test_case.at("name");
    }
}

TEST(BackendEvent, TaxonomyValid) {
    for (const char* type :
         {"app.lifecycle.changed", "view.state.changed", "view.activated",
          "view.deactivated", "view.available", "view.unavailable",
          "view.revived", "view.wip.timeout", "view.worker.died",
          "view.terminated", "view.resized",
          "input.key.pressed", "input.key.unhandled", "input.text",
          "input.paste", "input.mouse.pressed", "input.mouse.moved",
          "input.mouse.released", "input.mouse.wheel", "focus.request",
          "focus.in", "focus.out", "focus.within", "focus.scope.entered",
          "focus.trap.empty", "focus.trap.violation", "command.invoked",
          "command.completed", "command.failed", "command.cancelled",
          "provider.state.changed", "provider.sample", "timer.fired",
          "layout.oscillation", "widget.collapsed", "widget.error",
          "text.changed", "text.submitted", "text.validation_failed",
          "table.selection_changed", "table.sort_changed",
          "table.filter_changed", "table.cell_activated",
          "notification.posted", "notification.expired",
          "notification.acknowledged",
          "user.anything.goes"}) {
        EXPECT_TRUE(avui::valid_event_type(type)) << type;
    }
}

TEST(BackendEvent, TaxonomyInvalid) {
    for (const char* type :
         {"", "bogus", "input.key", "Input.key.pressed", "user.",
          "focus.scope.", "app..x", ".user.x", "user.x.", "input.key.Pressed"}) {
        EXPECT_FALSE(avui::valid_event_type(type)) << type;
    }
}

TEST(BackendEvent, UserNamespaceReserved) {
    EXPECT_TRUE(avui::is_user_event_type("user.custom"));
    EXPECT_FALSE(avui::is_user_event_type("input.text"));
}

TEST(BackendEvent, JsonRoundTrip) {
    Event e;
    e.type = "input.key.pressed";
    e.seq = 1042;
    e.ts_ms = 88123;
    e.source = "backend:ansi-vt";
    e.target = "avui://app/main/view/dashboard/widget/search";
    e.payload = nlohmann::json{{"key", "Enter"}, {"text", nullptr}};
    e.modifiers = {"ctrl"};
    e.phase = EventPhase::Target;
    e.trace_id = "tr-7f3a2c";

    const Event q = Event::deserialize(e.serialize());
    EXPECT_EQ(q.type, e.type);
    EXPECT_EQ(q.seq, e.seq);
    EXPECT_EQ(q.ts_ms, e.ts_ms);
    EXPECT_EQ(q.source, e.source);
    ASSERT_TRUE(q.target.has_value());
    EXPECT_EQ(*q.target, *e.target);
    EXPECT_EQ(q.payload, e.payload);
    EXPECT_EQ(q.modifiers, e.modifiers);
    EXPECT_EQ(q.phase, e.phase);
    EXPECT_FALSE(q.handled);
    EXPECT_FALSE(q.default_prevented);
    EXPECT_EQ(q.trace_id, e.trace_id);
    EXPECT_EQ(q.serialize(), e.serialize());
}

TEST(BackendEvent, ValidateRejectsBadRecords) {
    Event e;
    e.type = "not.in.the.taxonomy";
    EXPECT_THROW(e.validate(), EventError);

    e.type = "input.text";
    e.target = "not-an-avui-address";
    EXPECT_THROW(e.validate(), EventError);

    e.target = std::nullopt;
    EXPECT_NO_THROW(e.validate());
    e.modifiers = {"hyper"};
    EXPECT_THROW(e.validate(), EventError);
}

TEST(BackendEvent, FromJsonValidation) {
    EXPECT_THROW(Event::deserialize("{}"), EventError);
    Event valid;
    valid.type = "timer.fired";
    auto j = valid.to_json();
    j["$schema"] = "avui.event/v2";
    EXPECT_THROW(Event::from_json(j), EventError);
    EXPECT_THROW(Event::deserialize("{"), EventError);
}

TEST(BackendEvent, EmitterMonotonicSequencing) {
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter([&seq] { return ++seq; }, clock, "test",
                         EventEmitterOrigin::Application);

    const Event a = emitter.emit("timer.fired");
    clock.advance_ms(33);
    const Event b = emitter.emit("input.text", nlohmann::json{{"text", "x"}});
    clock.advance_ms(33);
    const Event c = emitter.emit("user.ping");

    EXPECT_LT(a.seq, b.seq);
    EXPECT_LT(b.seq, c.seq);
    EXPECT_EQ(a.ts_ms, 0);
    EXPECT_EQ(b.ts_ms, 33);
    EXPECT_EQ(c.ts_ms, 66);
    EXPECT_EQ(b.source, "test");
}

TEST(BackendEvent, EmitterNormalizesModifiersAndValidates) {
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter([&seq] { return ++seq; }, clock, "test");

    const Event e = emitter.emit("input.key.pressed", nullptr, std::nullopt,
                                 EventPhase::Target, {"ctrl", "shift", "ctrl"});
    EXPECT_EQ(e.modifiers, (std::vector<std::string>{"ctrl", "shift"}));

    EXPECT_THROW(emitter.emit("input.key.pressed", nullptr, std::nullopt,
                              EventPhase::Target, {"hyper"}),
                 EventError);
    EXPECT_THROW(emitter.emit("made.up.type"), EventError);
    EXPECT_EQ(seq, 1u);
}

TEST(BackendEvent, EmitterRejectsNonJsonPayloadBeforeDelivery) {
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter([&seq] { return ++seq; }, clock, "test");

    try {
        emitter.emit("timer.fired",
                     std::numeric_limits<double>::quiet_NaN());
        FAIL() << "non-finite payload accepted";
    } catch (const EventError& error) {
        EXPECT_EQ(error.kind(), EventErrorKind::InvalidPayload);
    }
    EXPECT_THROW(
        emitter.emit("timer.fired",
                     nlohmann::json::binary({std::uint8_t{1}})),
        EventError);
    EXPECT_THROW(
        emitter.emit("timer.fired", std::string("\xC3\x28", 2)),
        EventError);

    nlohmann::json invalid_key = nlohmann::json::object();
    invalid_key[std::string("\xC3\x28", 2)] = 1;
    EXPECT_THROW(emitter.emit("timer.fired", std::move(invalid_key)),
                 EventError);

    nlohmann::json too_deep = nullptr;
    for (std::size_t depth = 0; depth < 65; ++depth) {
        too_deep = nlohmann::json::array({std::move(too_deep)});
    }
    EXPECT_THROW(emitter.emit("timer.fired", std::move(too_deep)),
                 EventError);
    EXPECT_EQ(seq, 0u);
}

TEST(BackendEvent, UserNamespaceRequiresApplicationEmitter) {
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter framework([&seq] { return ++seq; }, clock, "framework");
    EXPECT_THROW(framework.emit("user.refresh"), EventError);
    EXPECT_EQ(seq, 0u);

    EventEmitter application([&seq] { return ++seq; }, clock, "application",
                             EventEmitterOrigin::Application);
    EXPECT_EQ(application.emit("user.refresh").type, "user.refresh");
}

} // namespace
