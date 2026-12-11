// Bounded agent composer editing, adapters, and lifecycle contracts.
#include <gtest/gtest.h>

#include <algorithm>
#include <memory>
#include <string>
#include <vector>

#include <avui/commands/commands.hpp>
#include <avui/data/transforms.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_composer.hpp>
#include <avui/widgets/builtins.hpp>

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

} // namespace
} // namespace avui::widgets::test
