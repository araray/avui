// Agent participant directory, roster projection, and lifecycle parity tests
// (AVUI-AGT-026 and AVUI-AGT-028).
#include <gtest/gtest.h>

#include <memory>
#include <string>
#include <vector>

#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_participants.hpp>
#include <avui/widgets/builtins.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

ParticipantEntry participant(std::string speaker_id, std::string label,
                            SpeakerKind kind, std::uint64_t generation,
                            std::string state) {
    ParticipantEntry value;
    value.speaker_id = std::move(speaker_id);
    value.label = std::move(label);
    value.kind = kind;
    value.generation = generation;
    value.state = std::move(state);
    value.speech_mode = "voice";
    value.authority_label = "full";
    value.memory_scope_label = "session";
    return value;
}

TEST(ParticipantDirectory, SanitizesAndBoundsEntriesBeforeCommit) {
    ParticipantDirectory directory;
    EXPECT_EQ(directory.revision(), 0u);
    ParticipantEntry escape = participant("alpha", "Ada\x1b]52;c;evil\x07X",
                                        SpeakerKind::Owner, 3, "running");
    escape.context_note = "line\nbreak";
    EXPECT_TRUE(directory.apply_snapshot({escape}, "alpha"));
    ASSERT_EQ(directory.size(), 1u);
    const ParticipantEntry* stored = directory.entry("alpha");
    ASSERT_NE(stored, nullptr);
    EXPECT_EQ(stored->label, "AdaX");
    EXPECT_EQ(stored->context_note, "line break");
    EXPECT_EQ(directory.revision(), 1u);

    ParticipantEntry bad = escape;
    bad.speaker_id = std::string(257, 's');
    EXPECT_THROW((directory.apply_snapshot({bad}, std::nullopt)),
                std::invalid_argument);
    bad = escape;
    bad.label = {};
    EXPECT_THROW((directory.apply_snapshot({bad}, std::nullopt)),
                std::invalid_argument);
    bad = escape;
    bad.state = std::string(65, 's');
    EXPECT_THROW((directory.apply_snapshot({bad}, std::nullopt)),
                std::invalid_argument);
    bad = escape;
    bad.engine = std::string(65, 'e');
    EXPECT_THROW((directory.apply_snapshot({bad}, std::nullopt)),
                std::invalid_argument);
    bad = escape;
    bad.context_note = std::string(257, 'c');
    EXPECT_THROW((directory.apply_snapshot({bad}, std::nullopt)),
                std::invalid_argument);
    bad = escape;
    bad.kind = static_cast<SpeakerKind>(99);
    EXPECT_THROW((directory.apply_snapshot({bad}, std::nullopt)),
                std::invalid_argument);
    // Every rejection left the committed state untouched.
    EXPECT_EQ(directory.size(), 1u);
    EXPECT_EQ(directory.revision(), 1u);
}

TEST(ParticipantDirectory, EnforcesCapacityBoundsAndLookup) {
    EXPECT_THROW((ParticipantDirectory{0}), std::invalid_argument);
    EXPECT_THROW((ParticipantDirectory{kMaxParticipantCapacity + 1}),
                 std::invalid_argument);
    ParticipantDirectory smallest{1};
    ParticipantDirectory largest{kMaxParticipantCapacity};
    EXPECT_EQ(smallest.capacity(), 1u);
    EXPECT_EQ(largest.capacity(), kMaxParticipantCapacity);

    ParticipantDirectory directory;
    EXPECT_EQ(directory.entry("missing"), nullptr);
    EXPECT_FALSE(directory.generation_of("missing").has_value());
    EXPECT_TRUE(directory.apply_snapshot(
        {participant("p-1", "Ada", SpeakerKind::Persona, 7, "running")},
        "p-1"));
    const ParticipantEntry* found = directory.entry("p-1");
    ASSERT_NE(found, nullptr);
    EXPECT_EQ(found->generation, 7u);
    ASSERT_TRUE(directory.generation_of("p-1").has_value());
    EXPECT_EQ(*directory.generation_of("p-1"), 7u);
}

TEST(ParticipantDirectory, SnapshotIsLastWinsOrderStableAndClampsCursor) {
    ParticipantDirectory directory;
    const ParticipantEntry alpha =
        participant("alpha", "Ada", SpeakerKind::Owner, 1, "running");
    const ParticipantEntry bob = participant("bob", "Bob",
                                           SpeakerKind::Delegated, 2,
                                           "waiting-approval");
    EXPECT_TRUE(directory.apply_snapshot({alpha, bob}, "bob"));
    ASSERT_EQ(directory.size(), 2u);
    EXPECT_EQ(directory.entries()[0].speaker_id, "alpha");
    EXPECT_EQ(directory.entries()[1].speaker_id, "bob");
    ASSERT_NE(directory.entry("bob"), nullptr);
    EXPECT_EQ(directory.entry("bob")->generation, 2u);
    ASSERT_TRUE(directory.cursor().has_value());
    EXPECT_EQ(*directory.cursor(), "bob");

    ParticipantEntry updated = alpha;
    updated.state = "succeeded";
    updated.generation = 5;
    EXPECT_TRUE(directory.apply_snapshot({bob, updated}, "alpha"));
    ASSERT_EQ(directory.size(), 2u);
    EXPECT_EQ(directory.entries()[0].speaker_id, "alpha");
    EXPECT_EQ(directory.entries()[0].state, "succeeded");
    EXPECT_EQ(directory.entries()[0].generation, 5u);
    EXPECT_EQ(directory.entries()[1].speaker_id, "bob");
    ASSERT_TRUE(directory.cursor().has_value());
    EXPECT_EQ(*directory.cursor(), "alpha");

    // Ids absent from the snapshot are removed; a cursor pointing at a
    // removed participant clamps to none.
    EXPECT_TRUE(directory.apply_snapshot({bob}, std::nullopt));
    EXPECT_EQ(directory.size(), 1u);
    EXPECT_EQ(directory.entry("alpha"), nullptr);
    EXPECT_FALSE(directory.cursor().has_value());

    // An identical snapshot is a no-op: no revision bump, no notification.
    std::uint64_t notifications = 0;
    const std::uint64_t observer =
        directory.add_observer([&notifications] { ++notifications; });
    const std::uint64_t revision = directory.revision();
    EXPECT_FALSE(directory.apply_snapshot({bob}, std::nullopt));
    EXPECT_EQ(directory.revision(), revision);
    EXPECT_EQ(notifications, 0u);
    EXPECT_TRUE(directory.remove_observer(observer));
    EXPECT_FALSE(directory.remove_observer(observer));
}

TEST(ParticipantDirectory, DropOldestEvictsAndCounts) {
    ParticipantDirectory directory{3};
    EXPECT_TRUE(directory.apply_snapshot(
        {participant("one", "One", SpeakerKind::Persona, 1, "running"),
         participant("two", "Two", SpeakerKind::Persona, 2, "pending"),
         participant("three", "Three", SpeakerKind::Tool, 3, "running"),
         participant("four", "Four", SpeakerKind::Persona, 4, "succeeded")},
        std::nullopt));
    EXPECT_EQ(directory.size(), 3u);
    EXPECT_EQ(directory.entry("one"), nullptr);
    EXPECT_EQ(directory.entries()[0].speaker_id, "two");
    EXPECT_EQ(directory.dropped_entries(), 1u);

    ParticipantDirectory single{1};
    EXPECT_TRUE(single.apply_snapshot(
        {participant("x1", "X", SpeakerKind::Persona, 1, "running")},
        "x1"));
    EXPECT_EQ(single.dropped_entries(), 0u);
    EXPECT_TRUE(single.apply_snapshot(
        {participant("x1", "X", SpeakerKind::Persona, 1, "running"),
         participant("x2", "X", SpeakerKind::Persona, 2, "running")},
        "x2"));
    EXPECT_EQ(single.size(), 1u);
    EXPECT_EQ(single.entry("x1"), nullptr);
    EXPECT_EQ(single.entry("x2")->label, "X");
    EXPECT_EQ(single.dropped_entries(), 1u);
    ASSERT_TRUE(single.cursor().has_value());
    EXPECT_EQ(*single.cursor(), "x2");
}

TEST(ParticipantDirectory, BoundedObserversAndRemoveRoundTrip) {
    ParticipantDirectory directory;
    std::uint64_t notified = 0;
    const std::uint64_t observer =
        directory.add_observer([&notified] { ++notified; });
    EXPECT_TRUE(directory.apply_snapshot(
        {participant("solo", "Solo", SpeakerKind::Persona, 1, "running")},
        "solo"));
    EXPECT_EQ(notified, 1u);
    EXPECT_TRUE(directory.remove_observer(observer));
    EXPECT_TRUE(directory.apply_snapshot(
        {participant("solo", "Solo", SpeakerKind::Persona, 2, "running")},
        "solo"));
    EXPECT_EQ(notified, 1u);
    EXPECT_EQ(directory.inspect()["observer_count"], 0);

    ParticipantDirectory capped;
    for (std::size_t index = 0; index < kMaxParticipantObservers; ++index) {
        (void)capped.add_observer([] {});
    }
    EXPECT_THROW(capped.add_observer([] {}), std::overflow_error);
}

TEST(ParticipantDirectory, InspectReportsEntriesAndBounds) {
    ParticipantDirectory directory{4};
    directory.apply_snapshot(
        {participant("p-1", "Ada", SpeakerKind::Persona, 7, "running")},
        "p-1");
    const nlohmann::json inspected = directory.inspect();
    EXPECT_EQ(inspected["participant_count"], 1);
    EXPECT_EQ(inspected["capacity"], 4);
    EXPECT_EQ(inspected["cursor"], "p-1");
    EXPECT_EQ(inspected["dropped_entries"], 0);
    EXPECT_EQ(inspected["bounds"]["max_capacity"], kMaxParticipantCapacity);
    EXPECT_EQ(inspected["bounds"]["max_speaker_id_bytes"],
              kMaxSpeakerIdBytes);
    EXPECT_EQ(inspected["bounds"]["max_observers"],
              kMaxParticipantObservers);
    ASSERT_TRUE(inspected["participants"].is_array());
    nlohmann::json expected = nlohmann::json{
        {"speaker_id", "p-1"},
        {"label", "Ada"},
        {"kind", "persona"},
        {"generation", 7},
        {"state", "running"},
        {"speech_mode", "voice"},
        {"authority_label", "full"},
        {"memory_scope_label", "session"},
        {"engine", ""},
        {"model_route", ""},
        {"budget_note", ""},
        {"context_note", ""}};
    EXPECT_EQ(inspected["participants"][0], expected);
}

TEST(ParticipantPane, IsNotARegisteredBuiltinWidget) {
    WidgetRegistry registry;
    ASSERT_TRUE(register_builtin_widgets(registry).ok);
    EXPECT_EQ(registry.lookup("agent-participants"), nullptr);
    ParticipantPane pane(config("unregistered"));
    EXPECT_EQ(pane.style_parts(),
              (std::vector<std::string>{"roster",
                                         "detail",
                                         "speaker-owner",
                                         "speaker-persona",
                                         "speaker-delegated",
                                         "speaker-tool",
                                         "pending",
                                         "running",
                                         "waiting-approval",
                                         "succeeded",
                                         "failed",
                                         "cancelled"}));
}

TEST(ParticipantPane, ProjectsRosterLinesDuplicateSuffixesAndRemoval) {
    ParticipantPane pane(config("roster"));
    EXPECT_EQ(pane.presentation_state(), PresentationState::Empty);
    EXPECT_TRUE(pane.directory().apply_snapshot(
        {participant("alpha", "Ada", SpeakerKind::Owner, 1, "running"),
         participant("bob", "Bob", SpeakerKind::Delegated, 2,
                     "waiting-approval"),
         participant("gamma", "Ada", SpeakerKind::Tool, 3, "drifting")},
        "alpha"));
    EXPECT_EQ(pane.presentation_state(), PresentationState::Normal);
    ASSERT_EQ(pane.roster_view().model().size(), 3u);
    EXPECT_EQ(pane.roster_view().model().at(0).at("id"), "alpha");
    EXPECT_EQ(pane.roster_view().model().at(1).at("id"), "bob");
    EXPECT_EQ(pane.roster_view().model().at(2).at("id"), "gamma");
    EXPECT_EQ(pane.roster_view().model().at(0).at("label"),
              "[*] Ada#lpha \xC2\xB7 [>] running");
    EXPECT_EQ(pane.roster_view().model().at(1).at("label"),
              "[d] Bob \xC2\xB7 [?] waiting-approval");
    EXPECT_EQ(pane.roster_view().model().at(2).at("label"),
              "[t] Ada#amma \xC2\xB7 drifting");

    // Absent ids leave the roster; the duplicate suffix reverts with them.
    EXPECT_TRUE(pane.directory().apply_snapshot(
        {participant("gamma", "Ada", SpeakerKind::Tool, 3, "drifting")},
        "gamma"));
    ASSERT_EQ(pane.roster_view().model().size(), 1u);
    EXPECT_EQ(pane.roster_view().model().at(0).at("id"), "gamma");
    EXPECT_EQ(pane.roster_view().model().at(0).at("label"),
              "[t] Ada \xC2\xB7 drifting");

    EXPECT_TRUE(pane.directory().apply_snapshot({}, std::nullopt));
    EXPECT_EQ(pane.roster_view().model().size(), 0u);
    EXPECT_EQ(pane.presentation_state(), PresentationState::Empty);
    EXPECT_EQ(pane.detail_view().export_text(), "No participant selected");
}

TEST(ParticipantPane, DetailShowsFieldsAndUnavailableMarkers) {
    ParticipantPane pane(config("detail"));
    EXPECT_EQ(pane.detail_view().export_text(), "No participant selected");
    EXPECT_TRUE(pane.directory().apply_snapshot(
        {participant("one", "One", SpeakerKind::Persona, 1, "running")},
        "one"));
    const std::string text = pane.detail_view().export_text();
    EXPECT_NE(text.find("[p] One"), std::string::npos);
    EXPECT_NE(text.find("Kind: persona"), std::string::npos);
    EXPECT_NE(text.find("Generation: 1"), std::string::npos);
    EXPECT_NE(text.find("State: [>] running"), std::string::npos);
    EXPECT_NE(text.find("Speech mode: voice"), std::string::npos);
    EXPECT_NE(text.find("Authority: full"), std::string::npos);
    EXPECT_NE(text.find("Memory scope: session"), std::string::npos);
    EXPECT_NE(text.find("Engine: (unavailable)"), std::string::npos);
    EXPECT_NE(text.find("Model route: (unavailable)"), std::string::npos);
    EXPECT_NE(text.find("Budget: (unavailable)"), std::string::npos);
    EXPECT_NE(text.find("Context: (unavailable)"), std::string::npos);

    const nlohmann::json inspected = pane.inspect();
    ASSERT_NE(pane.selected_entry(), nullptr);
    EXPECT_EQ(inspected["selected_participant"], "one");
    EXPECT_EQ(inspected["detail_focused"], false);
    EXPECT_EQ(inspected["accessibility"]["role"], "list");
    EXPECT_EQ(inspected["accessibility"]["label"],
              "Agent participant roster");
    EXPECT_EQ(inspected["accessibility"]["entry_count"], 1);
    EXPECT_EQ(inspected["accessibility"]["detail_role"], "document");
}

TEST(ParticipantPane, CommandsAndKeyboardDriveThePane) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    std::uint64_t sequence = 0;
    EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                         "agent-participants-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    router.set_focus_manager(&focus);
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    tree_config.commands = &commands;
    tree_config.router = &router;
    tree_config.focus = &focus;
    WidgetTree tree(tree_config);

    ParticipantDirectory directory;
    EXPECT_TRUE(directory.apply_snapshot(
        {participant("alpha", "Ann", SpeakerKind::Owner, 1, "running"),
         participant("bravo", "Bob", SpeakerKind::Delegated, 2,
                     "waiting-approval")},
        "alpha"));
    auto owner =
        std::make_unique<ParticipantPane>(config("pane"), directory);
    ParticipantPane& mounted =
        static_cast<ParticipantPane&>(tree.mount_root(std::move(owner)));
    layout::LayoutContext layout;
    mounted.measure(layout, Size{90, 18});
    mounted.arrange(layout, Rect{0, 0, 90, 18});
    focus.push_scope(focus::ScopeConfig{"main", &mounted});
    queue.drain();
    ASSERT_TRUE(focus.request_focus(mounted, "test"));
    ASSERT_NE(mounted.selected_entry(), nullptr);
    EXPECT_EQ(mounted.selected_entry()->speaker_id, "alpha");

    commands::CommandContext context;
    context.target = &mounted;
    EXPECT_TRUE(commands.is_enabled("participant.cursor.move", context));
    EXPECT_EQ(commands
                  .invoke("participant.cursor.move", {{"delta", 1}}, context)
                  .status,
              commands::CommandStatus::Completed);
    ASSERT_NE(mounted.selected_entry(), nullptr);
    EXPECT_EQ(mounted.selected_entry()->speaker_id, "bravo");
    EXPECT_EQ(commands
                  .invoke("participant.cursor.move", {{"delta", -1}}, context)
                  .status,
              commands::CommandStatus::Completed);
    EXPECT_EQ(mounted.selected_entry()->speaker_id, "alpha");
    EXPECT_EQ(commands
                  .invoke("participant.cursor.page", {{"pages", 1}}, context)
                  .status,
              commands::CommandStatus::Completed);
    EXPECT_EQ(mounted.selected_entry()->speaker_id, "bravo");

    // Ownership: an unmounted pane never registered, so the live handlers
    // stay Disabled for its targets.
    ParticipantPane foreign(config("foreign"));
    commands::CommandContext foreign_context;
    foreign_context.target = &foreign;
    EXPECT_EQ(commands
                  .invoke("participant.cursor.move", {{"delta", 1}},
                          foreign_context)
                  .status,
              commands::CommandStatus::Disabled);

    // Keyboard: Down moves the cursor, Enter focuses the detail pane, Esc
    // returns, Space toggles the frozen selection.
    router.dispatch_input(emitter.emit("input.key.pressed",
                                     {{"key", "Down"}, {"repeat", false}}));
    EXPECT_EQ(mounted.selected_entry()->speaker_id, "bravo");
    router.dispatch_input(emitter.emit("input.key.pressed",
                                     {{"key", "Enter"}, {"repeat", false}}));
    EXPECT_TRUE(mounted.detail_focused());
    // While the detail pane holds focus the roster handler stays silent.
    router.dispatch_input(emitter.emit("input.key.pressed",
                                     {{"key", "Down"}, {"repeat", false}}));
    EXPECT_EQ(mounted.selected_entry()->speaker_id, "bravo");
    router.dispatch_input(emitter.emit("input.key.pressed",
                                     {{"key", "Esc"}, {"repeat", false}}));
    EXPECT_FALSE(mounted.detail_focused());
    router.dispatch_input(emitter.emit("input.key.pressed",
                                     {{"key", "Space"}, {"repeat", false}}));
    EXPECT_EQ(mounted.selected_speaker_ids(),
              (std::vector<std::string>{"bravo"}));
    EXPECT_EQ(commands
                  .invoke("participant.selection.clear",
                           nlohmann::json::object(), context)
                  .status,
              commands::CommandStatus::Completed);
    EXPECT_TRUE(mounted.selected_speaker_ids().empty());
}

TEST(ParticipantPane, UnmountDetachesHandlersAndObserver) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    std::uint64_t sequence = 0;
    EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                         "agent-participants-unmount"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    router.set_focus_manager(&focus);
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    tree_config.commands = &commands;
    tree_config.router = &router;
    tree_config.focus = &focus;
    WidgetTree tree(tree_config);

    ParticipantDirectory external;
    EXPECT_TRUE(external.apply_snapshot(
        {participant("one", "One", SpeakerKind::Persona, 1, "running")},
        "one"));
    auto owner =
        std::make_unique<ParticipantPane>(config("pane"), external);
    ParticipantPane& mounted =
        static_cast<ParticipantPane&>(tree.mount_root(std::move(owner)));
    layout::LayoutContext layout;
    mounted.measure(layout, Size{90, 18});
    mounted.arrange(layout, Rect{0, 0, 90, 18});
    focus.push_scope(focus::ScopeConfig{"main", &mounted});
    queue.drain();
    ASSERT_TRUE(focus.request_focus(mounted, "test"));
    ASSERT_TRUE(mounted.focus_detail());
    EXPECT_TRUE(mounted.detail_focused());
    EXPECT_EQ(external.inspect()["observer_count"], 1);

    commands::CommandContext context;
    context.target = &mounted;
    EXPECT_TRUE(commands.is_enabled("participant.detail.close", context));

    std::unique_ptr<Widget> detached = tree.unmount("pane");
    queue.drain();
    EXPECT_FALSE(mounted.detail_focused());
    EXPECT_FALSE(commands.is_enabled("participant.cursor.move", context));
    commands::CommandContext roster_context;
    roster_context.target = &mounted.roster_view();
    EXPECT_FALSE(commands.is_enabled("list.cursor_move", roster_context));
    detached.reset();
    // The pane (and its directory observer) is gone; the external
    // directory survives intact.
    EXPECT_EQ(external.size(), 1u);
    EXPECT_EQ(external.inspect()["observer_count"], 0);
}

} // namespace
} // namespace avui::widgets::test
