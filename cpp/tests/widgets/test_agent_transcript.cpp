// Agent transcript model, streaming, projection, and lifecycle parity tests.
#include <gtest/gtest.h>

#include <algorithm>
#include <memory>
#include <string>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/control/audit.hpp>
#include <avui/events/channels.hpp>
#include <avui/runtime/interrupt.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_transcript.hpp>
#include <avui/widgets/builtins.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

TEST(AgentTranscriptModel, EnforcesMetadataStatusAndBlockRetention) {
    AgentTranscriptConfig limits;
    limits.capacity = 2;
    limits.max_block_bytes = 64;
    limits.max_total_bytes = 128;
    limits.max_total_lines = 10;
    AgentTranscriptModel model(limits);
    std::vector<TranscriptChange> changes;
    model.add_observer(
        [&changes](const TranscriptChange& change) { changes.push_back(change); });

    const std::uint64_t first = model.append_block(
        TranscriptRole::User, "first\x1b]52;c;secret\x07", 1000);
    const std::uint64_t second = model.append_block(
        TranscriptRole::Assistant, {}, 1010, TranscriptStatus::Pending);
    EXPECT_TRUE(model.set_status(second, TranscriptStatus::Streaming));
    EXPECT_TRUE(model.append_chunk(second, "answer"));
    EXPECT_TRUE(model.set_status(second, TranscriptStatus::Complete));
    const std::uint64_t third = model.append_block(
        TranscriptRole::Tool, "result", 1020, TranscriptStatus::Complete,
        "shell", "call-1", {}, "trace-tool-1");

    EXPECT_EQ(model.size(), 2u);
    EXPECT_EQ(model.block(first), nullptr);
    ASSERT_NE(model.block(second), nullptr);
    EXPECT_EQ(model.block(second)->content, "answer");
    ASSERT_NE(model.block(third), nullptr);
    EXPECT_EQ(model.block(third)->tool_name, "shell");
    EXPECT_EQ(model.block(third)->trace_id, "trace-tool-1");
    EXPECT_EQ(model.inspect()["blocks"][1]["trace_id"], "trace-tool-1");
    EXPECT_EQ(model.dropped_blocks(), 1u);
    ASSERT_FALSE(changes.empty());
    EXPECT_EQ(changes.back().evicted_block_ids,
              (std::vector<std::uint64_t>{first}));
    EXPECT_THROW(model.append_block(TranscriptRole::User, "bad", 1,
                                    TranscriptStatus::Streaming),
                 std::invalid_argument);
    EXPECT_THROW(model.append_block(TranscriptRole::System, "bad", 1,
                                    TranscriptStatus::Complete, "tool",
                                    "call"),
                 std::invalid_argument);
    EXPECT_THROW(model.append_block(static_cast<TranscriptRole>(255), "bad", 1),
                 std::invalid_argument);
}

TEST(AgentTranscriptStream, CoalescesTokensAndMaterializesOrderedGapBlocks) {
    AgentTranscriptModel model;
    AgentTranscriptStream stream(model, TranscriptRole::Assistant, 2000, {},
                                 {}, 33);
    stream.feed("hello ", 7, 0);
    EXPECT_TRUE(stream.flush_due(33));
    stream.feed("world", 9, 34);
    stream.finish(67);

    ASSERT_EQ(model.size(), 3u);
    EXPECT_EQ(model.blocks()[0].content, "hello ");
    EXPECT_EQ(model.blocks()[0].status, TranscriptStatus::Complete);
    EXPECT_EQ(model.blocks()[1].status, TranscriptStatus::InterruptedGap);
    EXPECT_EQ(model.blocks()[1].gap_from, 8u);
    EXPECT_EQ(model.blocks()[1].gap_to, 8u);
    EXPECT_EQ(model.blocks()[2].content, "world");
    EXPECT_EQ(model.blocks()[2].status, TranscriptStatus::Complete);
    EXPECT_EQ(model.sequence_gaps(), 1u);
    EXPECT_EQ(model.missing_sequences(), 1u);
}

TEST(AgentTranscriptModel,
     PersistenceRestoresExactContentOrHonestMetadataOnlyState) {
    AgentTranscriptModel source;
    source.append_block(TranscriptRole::User, "keep me", 1000);
    source.append_block(TranscriptRole::Tool, "tool result", 1100,
                        TranscriptStatus::Complete, "shell", "call-1", {},
                        "trace-1");
    source.append_gap(8, 9, 1200);
    const nlohmann::json metadata = source.persistence_metadata();
    const nlohmann::json content = source.persistence_content();
    EXPECT_EQ(metadata.at("block_count"), 3);
    EXPECT_EQ(metadata.at("roles"),
              (nlohmann::json{{"user", 1},
                              {"assistant", 0},
                              {"system", 1},
                              {"tool", 1}}));

    AgentTranscriptModel exact;
    exact.restore_persistence(metadata, content);
    ASSERT_EQ(exact.blocks().size(), 3u);
    EXPECT_EQ(exact.blocks()[0].content, "keep me");
    EXPECT_EQ(exact.blocks()[1].content, "tool result");
    EXPECT_EQ(exact.blocks()[2].content,
              "messages lost here (sequence 8..9)");
    EXPECT_TRUE(std::all_of(
        exact.blocks().begin(), exact.blocks().end(),
        [](const TranscriptBlock& block) { return block.content_available; }));
    EXPECT_EQ(exact.sequence_gaps(), 1u);
    EXPECT_EQ(exact.missing_sequences(), 2u);

    AgentTranscriptModel metadata_only;
    metadata_only.restore_persistence(metadata);
    EXPECT_TRUE(std::all_of(metadata_only.blocks().begin(),
                            metadata_only.blocks().end(),
                            [](const TranscriptBlock& block) {
                                return !block.content_available &&
                                       block.content.empty();
                            }));
    AgentTranscript view(config("restored"), metadata_only);
    const std::string marker = "[content unavailable]";
    const std::string rendered = view.export_text();
    EXPECT_NE(rendered.find(marker), std::string::npos);
    EXPECT_EQ(view.inspect()["accessibility"]["blocks"][0]
                           ["content_available"],
              false);

    AgentTranscript viewport(config("viewport"), exact);
    viewport.restore_viewport_state(
        {{"anchor_block", 2}, {"following", false}});
    EXPECT_EQ(viewport.viewport_state(),
              (nlohmann::json{{"anchor_block", 2}, {"following", false}}));
    viewport.restore_viewport_state(
        {{"anchor_block", 999}, {"following", false}});
    EXPECT_EQ(viewport.viewport_state(),
              (nlohmann::json{{"anchor_block", 3}, {"following", false}}));

    const nlohmann::json before = exact.inspect();
    nlohmann::json broken = metadata;
    broken["block_count"] = 4;
    EXPECT_THROW(exact.restore_persistence(broken, content),
                 std::invalid_argument);
    EXPECT_EQ(exact.inspect(), before);
}

TEST(AgentTranscript, ContentPersistenceDefaultsOffAndAuditsEnableEdges) {
    EXPECT_FALSE(AgentTranscript(config("default")).persist_content());

    Application app("transcript-persistence-audit");
    WidgetTree::Config tree_config;
    tree_config.queue = &app.queue();
    WidgetTree tree(std::move(tree_config));
    AgentTranscriptConfig transcript_config;
    transcript_config.persist_content = true;
    auto transcript = std::make_unique<AgentTranscript>(
        config("transcript"), transcript_config);
    AgentTranscript* mounted = transcript.get();
    tree.mount_root(std::move(transcript));
    app.drain(4096);

    const auto initial = tree.operator_audit_log()->records();
    ASSERT_EQ(initial.size(), 1u);
    EXPECT_EQ(initial[0].event, "operation.invoke");
    EXPECT_EQ(initial[0].operation,
              std::optional<std::string>("transcript.persistence.enable"));
    EXPECT_EQ(initial[0].target,
              std::optional<std::string>(mounted->address()));

    mounted->set_persist_content(false);
    mounted->set_persist_content(true);
    EXPECT_EQ(tree.operator_audit_log()->records().size(), 2u);
    tree.shutdown_unmount_all();
    app.run_shutdown("test complete");
}

TEST(AgentTranscript, ProjectsStatusesCollapseTimestampsAndAccessibility) {
    AgentTranscriptModel model;
    const std::uint64_t user =
        model.append_block(TranscriptRole::User, "hello", 1000);
    const std::uint64_t assistant = model.append_block(
        TranscriptRole::Assistant, "answer", 1250,
        TranscriptStatus::Complete);
    model.append_block(TranscriptRole::Tool, "done", 1300,
                       TranscriptStatus::Complete, "shell", "call-9", {},
                       "trace-9");
    AgentTranscript view(config("transcript"), model);

    EXPECT_TRUE(view.following());
    EXPECT_NE(view.export_text().find("user [COMPLETE]"), std::string::npos);
    EXPECT_NE(view.export_text().find("assistant [COMPLETE]"),
              std::string::npos);
    EXPECT_NE(view.export_text().find("trace=trace-9"), std::string::npos);
    EXPECT_TRUE(model.toggle_collapsed(assistant));
    EXPECT_NE(view.export_text().find("collapsed (6 bytes, 1 lines)"),
              std::string::npos);
    view.set_timestamp_mode(TranscriptTimestampMode::Relative);
    EXPECT_NE(view.export_text().find("+250ms"), std::string::npos);
    const nlohmann::json inspected = view.inspect();
    EXPECT_EQ(inspected["agent_transcript"]["size"], 3);
    EXPECT_EQ(inspected["accessibility"]["role"], "log");
    EXPECT_EQ(inspected["accessibility"]["blocks"][0]["block_id"], user);
    const std::vector<std::string> parts = view.style_parts();
    EXPECT_NE(std::find(parts.begin(), parts.end(), "status-cancelled"),
              parts.end());
}

TEST(AgentTranscript, CommandsMountAndDetachWithTheWidget) {
    Queue queue;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                         "agent-transcript-test"};
    commands::CommandRegistry commands{emitter};
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.commands = &commands;
    tree_config.emitter = &emitter;
    WidgetTree tree(tree_config);
    auto owner = std::make_unique<AgentTranscript>(config("transcript"));
    const std::uint64_t block = owner->model().append_block(
        TranscriptRole::User, "hello", 1000);
    AgentTranscript& mounted = static_cast<AgentTranscript&>(
        tree.mount_root(std::move(owner)));
    queue.drain();

    commands::CommandContext context;
    context.target = &mounted;
    EXPECT_EQ(commands
                  .invoke("transcript.block.toggle", {{"block_id", block}},
                          context)
                  .status,
              commands::CommandStatus::Completed);
    ASSERT_NE(mounted.model().block(block), nullptr);
    EXPECT_TRUE(mounted.model().block(block)->collapsed);
    EXPECT_EQ(commands
                  .invoke("transcript.timestamps.toggle",
                          nlohmann::json::object(), context)
                  .value["timestamp_mode"],
              "relative");

    std::unique_ptr<Widget> detached = tree.unmount("transcript");
    queue.drain();
    EXPECT_FALSE(commands.is_enabled("transcript.block.toggle", context));
    detached.reset();
}

TEST(AgentTranscript, ForegroundInterruptMarksRealBlockCancelled) {
    VirtualClock clock;
    Application app("agent-transcript-interrupt", clock);
    InterruptController interrupts(app);
    Scope& turn = app.root_scope().create_child(ScopeKind::Command, "turn");
    AgentTranscriptModel model;
    const std::uint64_t block = model.append_block(
        TranscriptRole::Assistant, {}, 1000, TranscriptStatus::Streaming);
    interrupts.register_foreground(
        turn, "agent turn", [&model, block] { model.mark_cancelled(block); });

    EXPECT_EQ(interrupts.interrupt(), InterruptOutcome::ForegroundCancelled);
    ASSERT_NE(model.block(block), nullptr);
    EXPECT_EQ(model.block(block)->status, TranscriptStatus::Cancelled);
}

TEST(AgentTranscript, BuiltinRegistrationIsFocusableAndConstructible) {
    WidgetRegistry registry;
    ASSERT_TRUE(register_builtin_widgets(registry).ok);
    const WidgetRegistration* metadata = registry.lookup("agent-transcript");
    ASSERT_NE(metadata, nullptr);
    EXPECT_TRUE(metadata->focusable);
    std::unique_ptr<Widget> created =
        registry.create("agent-transcript", config("created"));
    EXPECT_NE(dynamic_cast<AgentTranscript*>(created.get()), nullptr);
}

} // namespace
} // namespace avui::widgets::test
