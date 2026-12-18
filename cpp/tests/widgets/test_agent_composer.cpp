// Bounded agent composer editing, adapters, and lifecycle contracts.
#include <gtest/gtest.h>

#include <algorithm>
#include <cstdlib>
#include <fstream>
#include <memory>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/data/transforms.hpp>
#include <avui/layout/engine.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_composer.hpp>
#include <avui/widgets/builtins.hpp>

#include "../golden/golden_harness.hpp"

#ifndef AVUI_SOURCE_DIR
#define AVUI_SOURCE_DIR "../.."
#endif

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

TEST(AgentComposerRegistries, PlainDataTemplatesAndHooksAreBounded) {
    AgentComposerConfig invalid;
    invalid.max_paste_bytes = std::size_t{1} << 20;
    EXPECT_THROW(AgentComposer(config("invalid"), invalid),
                 std::invalid_argument);

    PromptTemplateRegistry templates;
    std::string error;
    EXPECT_FALSE(templates.add({"bad name", "text", {}}, &error));
    EXPECT_TRUE(templates.add({"review.diff",
                               "Review {{path}} with severity {{severity}}.",
                               {"path", "severity"}},
                              &error))
        << error;
    EXPECT_EQ(templates.names(), (std::vector<std::string>{"review.diff"}));
    EXPECT_EQ(templates.expand("review.diff",
                               {{"path", "src/main.cpp"}, {"severity", 2}},
                               &error),
              "Review src/main.cpp with severity 2.");
    EXPECT_FALSE(
        templates.expand("review.diff", {{"path", "src/main.cpp"}}, &error)
            .has_value());
    EXPECT_NE(error.find("missing"), std::string::npos);

    AgentCompletionRegistry completions;
    EXPECT_TRUE(completions.add(
        {"local.words", "local",
         [](const AgentCompletionRequest&, AgentCompletionRegistry::Sink) {
             return AgentCompletionRegistry::Cancel{};
         }},
        &error))
        << error;
    EXPECT_NE(completions.lookup("local.words"), nullptr);
    EXPECT_FALSE(completions.add(
        {"local.words", "local",
         [](const AgentCompletionRequest&, AgentCompletionRegistry::Sink) {
             return AgentCompletionRegistry::Cancel{};
         }},
        &error));
    EXPECT_NE(error.find("duplicate"), std::string::npos);
}

TEST(AgentComposer, MultilineUndoRedoAndBoundedHistoryRecall) {
    AgentComposerConfig limits;
    limits.history_capacity = 2;
    limits.undo_capacity = 3;
    AgentComposer composer(config("composer"), limits);

    EXPECT_TRUE(composer.insert(u8"á\n🙂"));
    EXPECT_TRUE(composer.undo());
    EXPECT_EQ(composer.value(), "");
    EXPECT_TRUE(composer.redo());
    EXPECT_EQ(composer.value(), u8"á\n🙂");
    EXPECT_TRUE(composer.submit());
    EXPECT_TRUE(composer.insert("second"));
    EXPECT_TRUE(composer.submit());
    EXPECT_TRUE(composer.insert("third"));
    EXPECT_TRUE(composer.submit());
    ASSERT_EQ(composer.history().size(), 2u);
    EXPECT_EQ(composer.history()[0], "second");
    EXPECT_EQ(composer.history()[1], "third");

    EXPECT_TRUE(composer.insert("scratch"));
    EXPECT_TRUE(composer.history_previous());
    EXPECT_EQ(composer.value(), "third");
    EXPECT_TRUE(composer.history_previous());
    EXPECT_EQ(composer.value(), "second");
    EXPECT_FALSE(composer.history_previous());
    EXPECT_TRUE(composer.history_next());
    EXPECT_EQ(composer.value(), "third");
    EXPECT_TRUE(composer.history_next());
    EXPECT_EQ(composer.value(), "scratch");
    EXPECT_FALSE(composer.history_next());

    AgentComposer restored(config("restored"), limits);
    restored.restore_persistence_field(
        "history", composer.capture_persistence_field("history"));
    restored.restore_persistence_field(
        "draft", composer.capture_persistence_field("draft"));
    EXPECT_TRUE(restored.persist_history());
    EXPECT_FALSE(restored.persist_draft());
    EXPECT_EQ(restored.history(), composer.history());
    EXPECT_EQ(restored.value(), "scratch");
    EXPECT_TRUE(restored.draft_restored());
    restored.restore_persistence_field("draft", nullptr);
    EXPECT_TRUE(restored.value().empty());
    EXPECT_FALSE(restored.draft_restored());
}

// Covers AVUI-AGT-007: paste sanitizes strictly, inserts one atomic
// marked region, rejects oversize, and never submits.
TEST(AgentComposer, PasteIsAtomicSanitizedMarkedAndStrictlyBounded) {
    AgentComposerConfig limits;
    limits.max_paste_bytes = 64;
    AgentComposer composer(config("composer"), limits);

    std::string pasted = "\x1b[31mred";
    pasted.push_back('\0');
    pasted += "\tline\nnext";
    EXPECT_TRUE(composer.paste(std::move(pasted), true));
    EXPECT_EQ(composer.value(), "red     line\nnext");
    EXPECT_TRUE(composer.history().empty());
    EXPECT_EQ(composer.undo_depth(), 1u);
    ASSERT_TRUE(composer.paste_region().has_value());
    EXPECT_TRUE(composer.paste_region()->bracketed);
    EXPECT_GE(composer.stripped_paste_codepoints(), 2u);
    EXPECT_TRUE(composer.undo());
    EXPECT_EQ(composer.value(), "");

    EXPECT_FALSE(composer.paste(std::string(65, 'x')));
    EXPECT_FALSE(composer.paste("ok", false, true, 2));
    EXPECT_EQ(composer.rejected_pastes(), 2u);
    EXPECT_EQ(composer.value(), "");
}

TEST(AgentComposer, CompletionIsAsyncBoundedCancellableAndTimesOutSafely) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    std::uint64_t sequence = 0;
    EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                         "composer-test"};
    commands::CommandRegistry commands(emitter);
    AgentCompletionRegistry completions;
    std::vector<AgentCompletionRequest> requests;
    int cancelled = 0;
    auto adapter_lifetime = std::make_shared<int>(1);
    std::weak_ptr<int> adapter_weak = adapter_lifetime;
    std::string error;
    ASSERT_TRUE(completions.add(
        {"local.complete", "local",
         [&requests](const AgentCompletionRequest& request,
                     AgentCompletionRegistry::Sink sink) {
             requests.push_back(request);
             sink(AgentCompletionResult::success({{"alpha", "Alpha", ""},
                                                  {"beta", "Beta", ""},
                                                  {"gamma", "Gamma", ""}}));
             return AgentCompletionRegistry::Cancel{};
         }},
        &error))
        << error;
    ASSERT_TRUE(completions.add(
        {"local.once", "local",
         [&completions, held = adapter_lifetime,
          &adapter_weak](const AgentCompletionRequest&,
                         AgentCompletionRegistry::Sink sink) {
             EXPECT_TRUE(completions.remove("local.once"));
             EXPECT_FALSE(adapter_weak.expired());
             sink(AgentCompletionResult::success({{"once", "Once", ""}}));
             return AgentCompletionRegistry::Cancel{};
         }},
        &error))
        << error;
    adapter_lifetime.reset();
    ASSERT_TRUE(completions.add(
        {"local.stall", "local",
         [&requests, &cancelled](const AgentCompletionRequest& request,
                                 AgentCompletionRegistry::Sink) {
             requests.push_back(request);
             return AgentCompletionRegistry::Cancel(
                 [&cancelled] { ++cancelled; });
         }},
        &error))
        << error;
    std::vector<std::string> diagnostics;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    tree_config.commands = &commands;
    tree_config.agent_completions = &completions;
    tree_config.diagnostic_sink = [&diagnostics](std::string message) {
        diagnostics.push_back(std::move(message));
    };
    WidgetTree tree(std::move(tree_config));
    AgentComposerConfig options;
    options.completion_adapter = "local.complete";
    options.completion_candidates = 2;
    auto owner = std::make_unique<AgentComposer>(config("composer"), options);
    AgentComposer& composer =
        static_cast<AgentComposer&>(tree.mount_root(std::move(owner)));
    queue.drain();

    EXPECT_TRUE(composer.insert("al"));
    EXPECT_TRUE(composer.request_completion());
    EXPECT_TRUE(composer.completion_pending());
    ASSERT_FALSE(requests.empty());
    EXPECT_EQ(requests.back().text, "al");
    EXPECT_EQ(requests.back().candidate_limit, 2u);
    queue.drain();
    ASSERT_EQ(composer.completion_candidates().size(), 2u);
    EXPECT_EQ(composer.completion_candidates()[0].insert_text, "alpha");
    EXPECT_TRUE(composer.apply_completion(1));
    EXPECT_EQ(composer.value(), "albeta");

    EXPECT_TRUE(composer.properties().assign_config("completion_adapter",
                                                    "local.once"));
    EXPECT_TRUE(composer.request_completion());
    queue.drain();
    EXPECT_TRUE(adapter_weak.expired());
    ASSERT_EQ(composer.completion_candidates().size(), 1u);
    EXPECT_EQ(composer.completion_candidates()[0].insert_text, "once");

    EXPECT_TRUE(composer.properties().assign_config("completion_adapter",
                                                    "local.stall"));
    EXPECT_TRUE(
        composer.properties().assign_config("completion_budget_ms", 10));
    EXPECT_TRUE(composer.request_completion());
    EXPECT_TRUE(composer.insert("!"));
    EXPECT_FALSE(composer.completion_pending());
    EXPECT_EQ(cancelled, 1);
    EXPECT_TRUE(composer.request_completion());
    clock.advance_ms(10);
    scheduler.run_due();
    queue.drain();
    EXPECT_FALSE(composer.completion_pending());
    EXPECT_EQ(cancelled, 2);
    EXPECT_NE(std::find_if(diagnostics.begin(), diagnostics.end(),
                           [](const std::string& message) {
                               return message.find("request timed out") !=
                                      std::string::npos;
                           }),
              diagnostics.end());
}

TEST(AgentComposer, RegisteredHighlightTemplateAndExternalEditorStayEditable) {
    Queue queue;
    data::TransformRegistry transforms;
    transforms.add("prompt.highlights", [](const nlohmann::json& value,
                                           const nlohmann::json&) {
        return data::TransformResult::success(
            value.at("text").get<std::string>().find("TODO") !=
                    std::string::npos
                ? nlohmann::json::array(
                      {{{"name", "warning"}, {"needle", "TODO"}}})
                : nlohmann::json::array());
    });
    transforms.add(
        "prompt.worker",
        [](const nlohmann::json& value, const nlohmann::json&) {
            return data::TransformResult::success(value);
        },
        "", false, data::TransformPlacement::ManagedWorker);
    PromptTemplateRegistry templates;
    std::string error;
    ASSERT_TRUE(templates.add({"fix.todo", "Fix {{item}}", {"item"}}, &error));
    CallbackComposerExternalEditor editor([](std::string_view draft) {
        std::string edited = std::string(draft) + "\n\x1b[31mTODO";
        edited.push_back('\0');
        return std::optional<std::string>(std::move(edited));
    });
    std::vector<std::string> diagnostics;
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.transforms = &transforms;
    tree_config.prompt_templates = &templates;
    tree_config.composer_editor = &editor;
    tree_config.diagnostic_sink = [&diagnostics](std::string message) {
        diagnostics.push_back(std::move(message));
    };
    WidgetTree tree(std::move(tree_config));
    AgentComposerConfig options;
    options.highlight_transform = "prompt.highlights";
    auto owner = std::make_unique<AgentComposer>(config("composer"), options);
    AgentComposer& composer =
        static_cast<AgentComposer&>(tree.mount_root(std::move(owner)));
    queue.drain();

    EXPECT_TRUE(composer.expand_template("fix.todo", {{"item", "tests"}}));
    EXPECT_TRUE(composer.insert("!"));
    EXPECT_EQ(composer.value(), "Fix tests!");
    EXPECT_TRUE(composer.open_external_editor());
    EXPECT_EQ(composer.value(), "Fix tests!\nTODO");
    EXPECT_TRUE(composer.paste_region().has_value());
    ASSERT_EQ(composer.highlights().size(), 1u);
    EXPECT_EQ(composer.highlights().front().name, "warning");

    EXPECT_TRUE(composer.properties().assign_config("highlight_transform",
                                                    "prompt.worker"));
    EXPECT_TRUE(composer.insert("?"));
    EXPECT_NE(std::find_if(diagnostics.begin(), diagnostics.end(),
                           [](const std::string& message) {
                               return message.find("managed-worker") !=
                                      std::string::npos;
                           }),
              diagnostics.end());
}

TEST(AgentComposer, CommandsAndBuiltinRegistrationAttachAndDetach) {
    Queue queue;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                         "composer-test"};
    commands::CommandRegistry commands(emitter);
    PromptTemplateRegistry templates;
    std::string error;
    ASSERT_TRUE(templates.add({"hello", "Hello", {}}, &error));
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.commands = &commands;
    tree_config.prompt_templates = &templates;
    WidgetTree tree(std::move(tree_config));
    auto owner = std::make_unique<AgentComposer>(config("composer"));
    AgentComposer& composer =
        static_cast<AgentComposer&>(tree.mount_root(std::move(owner)));
    queue.drain();
    commands::CommandContext context;
    context.target = &composer;

    EXPECT_EQ(
        commands
            .invoke("composer.template.expand", {{"name", "hello"}}, context)
            .status,
        commands::CommandStatus::Completed);
    EXPECT_EQ(composer.value(), "Hello");
    EXPECT_EQ(
        commands.invoke("composer.submit", nlohmann::json::object(), context)
            .status,
        commands::CommandStatus::Completed);
    ASSERT_EQ(composer.history().size(), 1u);
    EXPECT_EQ(composer.history().front(), "Hello");

    std::unique_ptr<Widget> detached = tree.unmount("composer");
    queue.drain();
    EXPECT_FALSE(commands.is_enabled("composer.undo", context));
    detached.reset();

    WidgetRegistry registry;
    ASSERT_TRUE(register_builtin_widgets(registry).ok);
    const WidgetRegistration* metadata = registry.lookup("agent-composer");
    ASSERT_NE(metadata, nullptr);
    EXPECT_TRUE(metadata->focusable);
    std::unique_ptr<Widget> created =
        registry.create("agent-composer", config("created"));
    EXPECT_NE(dynamic_cast<AgentComposer*>(created.get()), nullptr);
}

TEST(AgentComposer, InlineSubmissionRetiresDraftBeforeNextInput) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    WidgetTree tree(std::move(tree_config));
    auto owner = std::make_unique<AgentComposer>(config("composer"));
    AgentComposer& composer =
        static_cast<AgentComposer&>(tree.mount_root(std::move(owner)));
    queue.drain();

    composer.set_submission_handler([](std::string,
                                       AgentComposer::SubmissionDone done) {
        done(true, "");
        return AgentComposer::SubmissionCancel{};
    });
    ASSERT_TRUE(composer.insert("/tower status"));
    ASSERT_TRUE(composer.submit());
    EXPECT_FALSE(composer.submission_pending());
    EXPECT_TRUE(composer.value().empty());
    ASSERT_TRUE(composer.insert("/tower teardown"));
    ASSERT_TRUE(composer.submit());
    ASSERT_EQ(composer.history().size(), 2u);
    EXPECT_EQ(composer.history()[0], "/tower status");
    EXPECT_EQ(composer.history()[1], "/tower teardown");
    EXPECT_TRUE(composer.value().empty());
}

TEST(AgentComposer, AsyncSubmissionPreservesSnapshotAndNewerEdits) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    WidgetTree tree(std::move(tree_config));
    auto owner = std::make_unique<AgentComposer>(config("composer"));
    AgentComposer& composer =
        static_cast<AgentComposer&>(tree.mount_root(std::move(owner)));
    queue.drain();
    std::vector<AgentComposer::SubmissionDone> completions;
    int cancelled = 0;
    composer.set_submission_handler([&completions, &cancelled](
                                        std::string,
                                        AgentComposer::SubmissionDone done) {
        completions.push_back(std::move(done));
        return AgentComposer::SubmissionCancel([&cancelled] { ++cancelled; });
    });

    EXPECT_TRUE(composer.insert("first"));
    EXPECT_TRUE(composer.submit());
    EXPECT_TRUE(composer.submission_pending());
    EXPECT_TRUE(composer.insert(" plus-new-edit"));
    ASSERT_EQ(completions.size(), 1u);
    completions.back()(true, "");
    queue.drain();
    ASSERT_EQ(composer.history().size(), 1u);
    EXPECT_EQ(composer.history().front(), "first");
    EXPECT_EQ(composer.value(), "first plus-new-edit");

    EXPECT_TRUE(composer.submit());
    EXPECT_TRUE(composer.submission_pending());
    EXPECT_TRUE(composer.cancel_or_clear());
    EXPECT_FALSE(composer.submission_pending());
    EXPECT_EQ(cancelled, 1);
    EXPECT_EQ(composer.value(), "first plus-new-edit");
}

TEST(AgentComposer, SubmissionHandlerMayReplaceItselfDuringDelivery) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    WidgetTree tree(std::move(tree_config));
    auto owner = std::make_unique<AgentComposer>(config("self-replacing"));
    AgentComposer& composer =
        static_cast<AgentComposer&>(tree.mount_root(std::move(owner)));
    queue.drain();

    std::size_t calls = 0;
    auto lifetime = std::make_shared<int>(1);
    const std::weak_ptr<int> weak_lifetime = lifetime;
    composer.set_submission_handler(
        [&composer, &calls, held = lifetime,
         weak_lifetime](std::string, AgentComposer::SubmissionDone) {
            ++calls;
            composer.set_submission_handler({});
            EXPECT_FALSE(weak_lifetime.expired());
            EXPECT_EQ(*held, 1);
            return AgentComposer::SubmissionCancel{};
        });
    lifetime.reset();

    ASSERT_TRUE(composer.insert("draft"));
    EXPECT_TRUE(composer.submit());
    EXPECT_EQ(calls, 1u);
    EXPECT_TRUE(weak_lifetime.expired());
    EXPECT_TRUE(composer.submission_pending());
    EXPECT_TRUE(composer.cancel_or_clear());
    EXPECT_FALSE(composer.submission_pending());
    EXPECT_EQ(composer.value(), "draft");
}

TEST(AgentComposer, EvictedSubmissionCompletionTimesOutAndRestoresComposer) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    std::vector<std::string> diagnostics;
    tree_config.diagnostic_sink = [&diagnostics](std::string message) {
        diagnostics.push_back(std::move(message));
    };
    WidgetTree tree(std::move(tree_config));
    AgentComposerConfig options;
    options.submission_timeout_ms = 25;
    auto owner = std::make_unique<AgentComposer>(config("composer"), options);
    AgentComposer& composer =
        static_cast<AgentComposer&>(tree.mount_root(std::move(owner)));
    queue.drain();

    AgentComposer::SubmissionDone completion;
    int cancelled = 0;
    composer.set_submission_handler([&completion, &cancelled](
                                        std::string,
                                        AgentComposer::SubmissionDone done) {
        completion = std::move(done);
        return AgentComposer::SubmissionCancel([&cancelled] { ++cancelled; });
    });
    ASSERT_TRUE(composer.insert("keep this draft"));
    ASSERT_TRUE(composer.submit());
    ASSERT_TRUE(completion);
    completion(true, "");

    for (std::size_t index = 0; index < lane_capacity(Lane::Provider);
         ++index) {
        Message filler;
        filler.lane = Lane::Provider;
        filler.coalesce_key =
            "evict-composer-submission:" + std::to_string(index);
        filler.fn = [] {};
        EXPECT_NE(queue.post(std::move(filler)), PostResult::Rejected);
    }

    clock.advance_ms(25);
    scheduler.run_due();
    queue.drain();

    EXPECT_FALSE(composer.submission_pending());
    EXPECT_EQ(cancelled, 1);
    EXPECT_TRUE(composer.history().empty());
    EXPECT_EQ(composer.value(), "keep this draft");
    const nlohmann::json state = composer.inspect().at("agent_composer");
    EXPECT_EQ(state.at("submission_timeouts"), 1);
    EXPECT_EQ(state.at("dropped_submission_results"), 0);
    EXPECT_NE(std::find_if(diagnostics.begin(), diagnostics.end(),
                           [](const std::string& message) {
                               return message.find("submission timed out") !=
                                      std::string::npos;
                           }),
              diagnostics.end());
}

// AVUI-WID-069 migration guard: replay the mention-by-ID flow against the current
// AgentCompletionRegistry path and byte-compare the canonical record stream
// against the golden shared with the Python runtime. Cursor positions are
// recorded as [line_index, grapheme] because raw line ids differ across
// runtimes, and no paste_region is recorded for the same reason.
std::vector<AgentCompletionCandidate> mention_candidates() {
    return {
        {"@[ada:p-7f3a] ", "Ada", "persona p-7f3a"},
        {"@[grace:p-9c21] ", "Grace (review)", "persona p-9c21"},
        {"@[tools.lint:p-0042] ", "lint tool", "tool p-0042"},
    };
}

void expect_transcript_golden(const std::vector<std::string>& lines) {
    std::string actual;
    for (const std::string& line : lines) {
        actual += line;
        actual += '\n';
    }
    const std::string path =
        std::string(AVUI_SOURCE_DIR) +
        "/tests/golden/composer-mention/mention_transcript.jsonl";
    const char* update = std::getenv("AVUI_UPDATE_GOLDEN");
    if (update != nullptr && std::string(update) == "1") {
        std::ofstream out(path, std::ios::binary | std::ios::trunc);
        ASSERT_TRUE(out.good()) << "cannot write golden file " << path;
        out << actual;
        return;
    }
    std::ifstream in(path, std::ios::binary);
    ASSERT_TRUE(in.good()) << "missing golden file " << path
                           << " (regenerate with AVUI_UPDATE_GOLDEN=1)";
    std::ostringstream expected;
    expected << in.rdbuf();
    EXPECT_EQ(actual, expected.str())
        << "composer mention transcript diverged from " << path
        << " (regenerate with AVUI_UPDATE_GOLDEN=1)";
}

void drive_mention_transcript(std::vector<std::string>& lines) {
    Queue queue;
    VirtualClock clock;
    Scheduler scheduler(clock, queue);
    std::uint64_t sequence = 0;
    EventEmitter emitter{[&sequence] { return ++sequence; }, clock,
                         "composer-test"};
    commands::CommandRegistry commands(emitter);
    AgentCompletionRegistry completions;
    std::vector<AgentCompletionRequest> requests;
    std::vector<AgentCompletionRegistry::Sink> held_sinks;
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    int cancelled = 0;
    const std::vector<AgentCompletionCandidate> candidates = mention_candidates();
    std::string error;

    ASSERT_TRUE(completions.add(
        {"mention.directory", "mention",
         [&requests, &candidates](const AgentCompletionRequest& request,
                                  AgentCompletionRegistry::Sink sink) {
             requests.push_back(request);
             sink(AgentCompletionResult::success(candidates));
             return AgentCompletionRegistry::Cancel{};
         }},
        &error))
        << error;
    ASSERT_TRUE(completions.add(
        {"mention.async", "mention",
         [&requests, &held_sinks, &cancelled](
             const AgentCompletionRequest& request,
             AgentCompletionRegistry::Sink sink) {
             requests.push_back(request);
             held_sinks.push_back(std::move(sink));
             return AgentCompletionRegistry::Cancel(
                 [&cancelled] { ++cancelled; });
         }},
        &error))
        << error;
    ASSERT_TRUE(completions.add(
        {"mention.stall", "mention",
         [&requests, &cancelled](const AgentCompletionRequest& request,
                                 AgentCompletionRegistry::Sink) {
             requests.push_back(request);
             return AgentCompletionRegistry::Cancel(
                 [&cancelled] { ++cancelled; });
         }},
        &error))
        << error;

    WidgetTree::Config tree_config;
    tree_config.queue = &queue;
    tree_config.scheduler = &scheduler;
    tree_config.commands = &commands;
    tree_config.emitter = &emitter;
    tree_config.agent_completions = &completions;
    tree_config.diagnostic_sink = [&diagnostics](std::string message) {
        diagnostics.push_back(std::move(message));
    };
    tree_config.widget_event_sink = [&widget_events](const Event& event) {
        widget_events.push_back(event);
    };
    WidgetTree tree(std::move(tree_config));
    AgentComposerConfig options;
    options.completion_adapter = "mention.directory";
    options.completion_budget_ms = 25;
    options.completion_candidates = 2;
    auto owner = std::make_unique<AgentComposer>(config("composer"), options);
    AgentComposer& composer =
        static_cast<AgentComposer&>(tree.mount_root(std::move(owner)));
    queue.drain();
    commands::CommandContext context;
    context.target = &composer;

    auto invoke = [&commands, &context](const char* name, nlohmann::json args) {
        return commands.invoke(name, std::move(args), context).status ==
               commands::CommandStatus::Completed;
    };
    auto position = [&composer](const TextLocation& location) {
        return nlohmann::json::array(
            {composer.buffer().find_line(location.line_id).value(),
             location.grapheme});
    };
    auto record_draft = [&] {
        lines.push_back(nlohmann::json{
            {"record", "draft"},
            {"value", composer.value()},
            {"cursor", position(composer.cursor())},
        }.dump());
    };
    auto record_request = [&](bool ok) {
        const AgentCompletionRequest& request = requests.back();
        lines.push_back(nlohmann::json{
            {"record", "request"},
            {"ok", ok},
            {"id", request.id},
            {"text", request.text},
            {"cursor", position(request.cursor)},
            {"budget_ms", request.budget_ms},
            {"candidate_limit", request.candidate_limit},
        }.dump());
    };

    // A: mention request, candidate truncation, apply over a selection, submit.
    composer.insert("@");
    record_draft();
    composer.insert("ad");
    record_draft();
    record_request(invoke("composer.complete", nlohmann::json::object()));
    queue.drain();
    nlohmann::json entries = nlohmann::json::array();
    for (const AgentCompletionCandidate& candidate :
         composer.completion_candidates()) {
        entries.push_back(nlohmann::json::array(
            {candidate.insert_text, candidate.display, candidate.detail}));
    }
    lines.push_back(nlohmann::json{
        {"record", "candidates"},
        {"entries", std::move(entries)},
    }.dump());
    lines.push_back(nlohmann::json{
        {"record", "apply"},
        {"index", 9},
        {"ok", invoke("composer.completion.apply", {{"index", 9}})},
    }.dump());
    invoke("text.select", {{"mode", "all"}});
    const std::pair<TextLocation, TextLocation> selection = composer.selection();
    lines.push_back(nlohmann::json{
        {"record", "selection"},
        {"begin", position(selection.first)},
        {"end", position(selection.second)},
    }.dump());
    lines.push_back(nlohmann::json{
        {"record", "apply"},
        {"index", 0},
        {"ok", invoke("composer.completion.apply", {{"index", 0}})},
    }.dump());
    record_draft();
    composer.insert(" please run the suite");
    record_draft();
    invoke("composer.submit", nlohmann::json::object());
    std::string submitted_value;
    for (const Event& event : widget_events) {
        if (event.type == "text.submitted") {
            submitted_value = event.payload.at("value").get<std::string>();
        }
    }
    lines.push_back(nlohmann::json{
        {"record", "submitted"},
        {"value", submitted_value},
    }.dump());
    record_draft();

    // B: an edit after the request cancels it; the late result is dropped.
    composer.properties().assign_config("completion_adapter", "mention.async");
    composer.insert("@");
    record_draft();
    record_request(invoke("composer.complete", nlohmann::json::object()));
    composer.insert("x");
    record_draft();
    lines.push_back(nlohmann::json{
        {"record", "request_cancelled"},
        {"count", cancelled},
    }.dump());
    held_sinks.back()(AgentCompletionResult::success(candidates));
    queue.drain();
    nlohmann::json stale_state = composer.inspect().at("agent_composer");
    lines.push_back(nlohmann::json{
        {"record", "stale_dropped"},
        {"value", composer.value()},
        {"pending", stale_state.at("completion_pending")},
        {"results", stale_state.at("completion_results")},
    }.dump());

    // C: a stalled adapter times out at the budget and cancels cleanly.
    composer.properties().assign_config("completion_adapter", "mention.stall");
    record_request(invoke("composer.complete", nlohmann::json::object()));
    clock.advance_ms(25);
    scheduler.run_due();
    queue.drain();
    lines.push_back(nlohmann::json{
        {"record", "diagnostic"},
        {"message", diagnostics.back()},
    }.dump());
    lines.push_back(nlohmann::json{
        {"record", "request_cancelled"},
        {"count", cancelled},
    }.dump());

    // D: an unregistered adapter name is diagnosed, never started.
    composer.properties().assign_config("completion_adapter",
                                        "mention.missing");
    lines.push_back(nlohmann::json{
        {"record", "request"},
        {"ok", invoke("composer.complete", nlohmann::json::object())},
    }.dump());
    lines.push_back(nlohmann::json{
        {"record", "diagnostic"},
        {"message", diagnostics.back()},
    }.dump());

    // E: final state, minus paste_region (runtime-specific line ids).
    nlohmann::json state = composer.inspect().at("agent_composer");
    state.erase("paste_region");
    state["record"] = "state";
    lines.push_back(state.dump());
}

TEST(AgentComposer, MentionTranscriptMatchesSharedGolden) {
    std::vector<std::string> first;
    drive_mention_transcript(first);
    std::vector<std::string> second;
    drive_mention_transcript(second);
    EXPECT_EQ(first, second)
        << "mention transcript must be byte-stable across runs";
    ASSERT_GE(first.size(), 20u);
    expect_transcript_golden(first);
}

backend::CapabilityProfile composer_golden_caps() {
    backend::CapabilityProfile profile;
    profile.color.level = ColorLevel::TrueColor;
    profile.unicode.utf8 = true;
    return profile;
}

TEST(AgentComposerGolden, MentionCompletionHintReachesHeadlessDisplayList) {
    golden::Harness harness({40, 6});
    AgentCompletionRegistry completions;
    const std::vector<AgentCompletionCandidate> candidates = mention_candidates();
    std::string error;
    ASSERT_TRUE(completions.add(
        {"mention.directory", "mention",
         [&candidates](const AgentCompletionRequest&,
                        AgentCompletionRegistry::Sink sink) {
             sink(AgentCompletionResult::success(candidates));
             return AgentCompletionRegistry::Cancel{};
         }},
        &error))
        << error;

    Scheduler scheduler(harness.clock(), harness.app().queue());
    tags::TagIndex tag_index;
    style::Theme theme;
    theme.name = "agent-composer-golden";
    theme.version = "1.0.0";
    theme.defaults.fg =
        style::ColorRef{Color::rgb(210, 220, 230), std::nullopt};
    tags::TypeRegistry types;
    types.register_type("View");
    types.register_type("AgentComposer");
    types.register_type("TextArea");
    style::ThemeCompileResult compiled = style::compile_theme(theme, &types);
    ASSERT_TRUE(compiled.ok());
    style::StyleEngine styles(std::move(*compiled.theme),
                              composer_golden_caps());
    layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};

    WidgetTree::Config tree_config;
    tree_config.queue = &harness.app().queue();
    tree_config.tag_index = &tag_index;
    tree_config.style_engine = &styles;
    tree_config.pipeline = &harness.pipeline();
    tree_config.emitter = &harness.emitter();
    tree_config.scheduler = &scheduler;
    tree_config.agent_completions = &completions;
    tree_config.address_prefix = "avui://app/golden/view/main/widget/";
    WidgetTree tree(std::move(tree_config));
    AgentComposerConfig options;
    options.completion_adapter = "mention.directory";
    options.completion_budget_ms = 25;
    options.completion_candidates = 2;
    auto owner = std::make_unique<AgentComposer>(config("composer"), options);
    AgentComposer& composer =
        static_cast<AgentComposer&>(tree.mount_root(std::move(owner)));
    harness.pipeline().set_style_engine(&styles);
    harness.pipeline().set_layout_root(&composer, &layout);
    harness.app().drain(128);

    auto commit_frame = [&] {
        harness.advance_ms(34);
        ASSERT_TRUE(harness.render());
        tree.note_frame_committed();
        harness.app().drain(128);
    };

    commit_frame();
    composer.insert("@");
    commit_frame();
    composer.insert("ad");
    commit_frame();
    composer.request_completion();
    harness.app().drain(128);
    commit_frame();
    composer.select_all();
    composer.apply_completion(0);
    commit_frame();
    harness.expect_golden("m4_agent_composer_mention");
}

} // namespace
} // namespace avui::widgets::test
