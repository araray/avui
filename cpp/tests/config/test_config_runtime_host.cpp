// End-to-end declarative plan -> mounted backend-neutral runtime host tests.
#include <gtest/gtest.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <functional>
#include <string_view>
#include <thread>

#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/config/binding_runtime.hpp>
#include <avui/config/provider_runtime.hpp>
#include <avui/config/runtime.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/events/channels.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/style/engine.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/progress_bar.hpp>

namespace avui::config::test {
namespace {

class RuntimeThemeFile {
  public:
    RuntimeThemeFile() {
        static std::atomic<std::uint64_t> sequence{0};
        const auto instant =
            std::chrono::steady_clock::now().time_since_epoch().count();
        const auto thread = std::hash<std::thread::id>{}(
            std::this_thread::get_id());
        path_ = std::filesystem::temp_directory_path() /
                ("avui-runtime-host-theme-" + std::to_string(instant) + "-" +
                 std::to_string(thread) + "-" +
                 std::to_string(++sequence) + ".yaml");
    }

    ~RuntimeThemeFile() {
        std::error_code ignored;
        (void)std::filesystem::remove(path_, ignored);
    }

    void write(std::string_view bytes) const {
        std::ofstream stream(path_, std::ios::binary | std::ios::trunc);
        ASSERT_TRUE(stream.good());
        stream << bytes;
        stream.close();
        ASSERT_TRUE(stream.good());
    }

    const std::filesystem::path& path() const noexcept { return path_; }

  private:
    std::filesystem::path path_;
};

void wait_for_theme_worker(const std::shared_ptr<ThreadExecutor>& executor,
                           std::uint64_t completed) {
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::seconds(2);
    while (executor->counters().completed < completed &&
           std::chrono::steady_clock::now() < deadline) {
        std::this_thread::yield();
    }
    ASSERT_GE(executor->counters().completed, completed);
}

ConstructionPlan plan_from(std::string_view source) {
    SourceResult parsed = parse_app_source(source, "runtime-host-test.yaml");
    if (!parsed.document.has_value()) {
        throw std::runtime_error("test source did not parse");
    }
    ConstructionResult built =
        build_app_construction_plan(std::move(*parsed.document));
    if (!built.ok()) {
        std::string detail = "test source did not produce a clean plan";
        if (!built.source.diagnostics.empty()) {
            detail += ": " + built.source.diagnostics.front().message;
        }
        throw std::runtime_error(detail);
    }
    return std::move(*built.plan);
}

ConstructionPlan complete_plan() {
    return plan_from(R"yaml(
schema: avui.app/v1
application: {name: Runtime Host, id: com.example.runtime-host, profile: core}
settings: {target_fps: 60}
providers:
  live-number: {type: static, value: 4}
models:
  status: {type: scalar, value_type: string, value: Ready}
transforms:
  at-least-eight: "max(value, 8)"
bindings:
  - {id: status-text, source: model:status, target: widget:title.text}
  - {id: live-progress, source: provider:live-number, target: widget:meter.value, transform: [at-least-eight]}
commands:
  quit-now: {command: command:app.quit}
keymaps:
  - {key: Ctrl+X, command: command:quit-now}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: title, text: Waiting}
          - {type: progress-bar, id: meter, min: 0, max: 10, value: 0}
          - {type: button, id: close, text: Close, command: command:quit-now}
)yaml");
}

TEST(ConfigRuntimeHost, ConstructionIsInertAndStartupMountsCompleteGraph) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost host(complete_plan(), backend, clock);

    EXPECT_FALSE(backend.initialized());
    EXPECT_EQ(host.application().state(), AppState::CREATED);
    EXPECT_EQ(host.selected_view_id(), "main");
    EXPECT_EQ(host.tree().mounted_count(), 0u);
    EXPECT_FALSE(host.providers().started());

    host.start();

    EXPECT_TRUE(backend.initialized());
    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_EQ(host.tree().mounted_count(), 4u);
    EXPECT_TRUE(host.providers().started());
    EXPECT_EQ(host.pipeline().frames_committed(), 1u);
    ASSERT_NE(host.focus().focused(), nullptr);
    EXPECT_EQ(host.focus().focused()->id(), "close");

    auto* title = dynamic_cast<widgets::Label*>(host.widgets().find("title"));
    auto* meter =
        dynamic_cast<widgets::ProgressBar*>(host.widgets().find("meter"));
    ASSERT_NE(title, nullptr);
    ASSERT_NE(meter, nullptr);
    EXPECT_EQ(title->text_property().get(), "Ready");
    EXPECT_DOUBLE_EQ(meter->value(), 8.0);
    ASSERT_NE(host.bindings().engine().lookup("live-progress"), nullptr);
    EXPECT_EQ(host.bindings()
                  .engine()
                  .lookup("live-progress")
                  ->counters()
                  .errors,
              0u);
    EXPECT_NE(backend.plain_text().find("Ready"), std::string::npos);

    commands::CommandContext context;
    const commands::CommandResult snapshot = host.commands().invoke(
        "app.diagnostics_dump", nullptr, std::move(context));
    ASSERT_EQ(snapshot.status, commands::CommandStatus::Completed);
    EXPECT_EQ(snapshot.value.at("view"), "main");
    EXPECT_EQ(snapshot.value.at("mounted_widgets"), 4);
    EXPECT_EQ(snapshot.value.at("providers_started"), true);
}

TEST(ConfigRuntimeHost, DeclarativeKeymapCanRequestOrderlyShutdown) {
    VirtualClock clock;
    backend::HeadlessBackend backend;
    {
        DeclarativeRuntimeHost host(complete_plan(), backend, clock);
        host.start();

        Event key;
        key.type = "input.key.pressed";
        key.source = "backend:headless";
        key.payload = {{"key", "Ctrl+X"}};
        backend.push_event(std::move(key));

        (void)host.run_cycle();
        if (host.application().state() == AppState::RUNNING) {
            (void)host.run_cycle();
        }
        EXPECT_EQ(host.application().state(), AppState::TERMINATED);
        EXPECT_FALSE(host.providers().started());
        EXPECT_EQ(host.tree().mounted_count(), 0u);
    }
    EXPECT_TRUE(backend.shutdown_called());
}

TEST(ConfigRuntimeHost, ControlZRunsManagedSuspensionAndRestoresTheView) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    DeclarativeRuntimeHost* active_host = nullptr;
    bool activity_called = false;
    RuntimeHostConfig config;
    config.suspension_activity = [&] {
        activity_called = true;
        ASSERT_NE(active_host, nullptr);
        EXPECT_EQ(active_host->application().state(), AppState::SUSPENDED);
        EXPECT_TRUE(active_host->application().queue().runtime_suspended());
        EXPECT_FALSE(backend.initialized());
        EXPECT_EQ(active_host->focus().scope_depth(), 0u);
        backend.resize(Size{72, 14});
    };
    DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                std::move(config));
    active_host = &host;
    host.start();
    ASSERT_NE(host.focus().focused(), nullptr);
    const std::string focused_id(host.focus().focused()->id());
    Widget* modal_root = host.widgets().find("close");
    ASSERT_NE(modal_root, nullptr);
    focus::ScopeConfig modal_scope;
    modal_scope.id = "suspension-test-modal";
    modal_scope.root = modal_root;
    modal_scope.default_target = modal_root;
    modal_scope.modal = true;
    host.focus().push_scope(std::move(modal_scope), "suspension-test");
    EXPECT_EQ(host.focus().scope_depth(), 2u);
    EXPECT_EQ(host.focus().trap_state(), focus::TrapState::TRAPPED);

    Event key;
    key.type = "input.key.pressed";
    key.source = "backend:headless";
    key.payload = {{"key", "Ctrl+Z"}};
    backend.push_event(std::move(key));
    (void)host.run_cycle();

    EXPECT_TRUE(activity_called);
    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_TRUE(backend.initialized());
    EXPECT_FALSE(host.application().queue().runtime_suspended());
    ASSERT_NE(host.session().capabilities(), nullptr);
    EXPECT_EQ(host.session().capabilities()->size, (Size{72, 14}));
    EXPECT_EQ(host.pipeline().viewport(), (Size{72, 14}));
    EXPECT_EQ(host.focus().scope_depth(), 2u);
    EXPECT_EQ(host.focus().trap_state(), focus::TrapState::TRAPPED);
    ASSERT_NE(host.focus().focused(), nullptr);
    EXPECT_EQ(host.focus().focused()->id(), focused_id);
    EXPECT_GE(backend.commits_succeeded(), 2u);

    EXPECT_NE(host.request_shutdown("suspension test complete"),
              PostResult::Rejected);
    (void)host.run_cycle();
}

TEST(ConfigRuntimeHost, ToolingModeLaysOutWithoutStartingProviders) {
    VirtualClock clock;
    backend::HeadlessBackend backend({{60, 12}, "1.0", 16});
    RuntimeHostConfig config;
    config.activate_providers = false;
    DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                std::move(config));

    host.start();

    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_FALSE(host.providers().started());
    EXPECT_EQ(host.pipeline().frames_committed(), 1u);
    ASSERT_EQ(host.pipeline().layout_recorder().records().size(), 4u);
    EXPECT_EQ(host.pipeline().layout_recorder().records().front().node_id,
              "root");
    EXPECT_NE(backend.plain_text().find("Ready"), std::string::npos);

    EXPECT_NE(host.request_shutdown("tooling layout captured"),
              PostResult::Rejected);
    (void)host.run_cycle();
    EXPECT_EQ(host.application().state(), AppState::TERMINATED);
    EXPECT_TRUE(backend.shutdown_called());
}

TEST(ConfigRuntimeHost, InjectedChannelHubIsSharedWithWidgetEventRouting) {
    const ConstructionPlan plan = plan_from(R"yaml(
schema: avui.app/v1
application: {name: Channels, id: com.example.channels, profile: core}
providers:
  activated: {type: channel, channel: widget.activated}
transforms:
  activated-command: "value.payload.command"
bindings:
  - {id: show-activation, source: provider:activated, target: widget:result.text, transform: [activated-command]}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: button, id: trigger, text: Trigger, command: command:app.diagnostics_dump}
          - {type: label, id: result, text: Waiting}
)yaml");
    VirtualClock clock;
    backend::HeadlessBackend backend;
    events::ChannelHub channels;
    RuntimeHostConfig config;
    config.providers.channels = &channels;
    DeclarativeRuntimeHost host(plan, backend, clock, std::move(config));
    host.start();

    auto* button =
        dynamic_cast<widgets::Button*>(host.widgets().find("trigger"));
    auto* result =
        dynamic_cast<widgets::Label*>(host.widgets().find("result"));
    ASSERT_NE(button, nullptr);
    ASSERT_NE(result, nullptr);
    commands::CommandContext context;
    context.target = button;
    EXPECT_EQ(host.commands()
                  .invoke("widget.activate", nullptr, std::move(context))
                  .status,
              commands::CommandStatus::Completed);
    for (int cycle = 0; cycle < 4 &&
                        result->text_property().get() == "Waiting";
         ++cycle) {
        (void)host.run_cycle();
    }
    EXPECT_EQ(result->text_property().get(), "app.diagnostics_dump");
}

TEST(ConfigRuntimeHost, RejectsMissingOrAmbiguousViewBeforeBackendAcquisition) {
    const ConstructionPlan multiple = plan_from(R"(
schema: avui.app/v1
application: {name: Multiple, id: com.example.multiple, profile: core}
views:
  main:
    children:
      - {type: label, id: one, text: One}
      - {type: label, id: two, text: Two}
)");
    VirtualClock clock;
    backend::HeadlessBackend backend;
    EXPECT_THROW(DeclarativeRuntimeHost(multiple, backend, clock),
                 RuntimeHostError);
    EXPECT_FALSE(backend.initialized());

    RuntimeHostConfig missing;
    missing.view_id = "missing";
    EXPECT_THROW(
        DeclarativeRuntimeHost(complete_plan(), backend, clock,
                               std::move(missing)),
        RuntimeHostError);
    EXPECT_FALSE(backend.initialized());
}

TEST(ConfigRuntimeHost, RejectsInvalidInjectedThemeOffTerminal) {
    VirtualClock clock;
    backend::HeadlessBackend backend;
    RuntimeHostConfig config;
    config.theme.emplace(); // empty name/version is structurally invalid
    try {
        DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                    std::move(config));
        FAIL() << "expected initial theme failure";
    } catch (const RuntimeHostError& error) {
        EXPECT_EQ(error.object_path(), "/themes");
    }
    EXPECT_FALSE(backend.initialized());
}

TEST(ConfigRuntimeHost,
     ThemeFileHotReloadIsAtomicAndInvalidEditLeavesApplicationRunning) {
    RuntimeThemeFile file;
    file.write(R"(
schema: avui.theme/v1
name: initial-file-theme
version: 1.0.0
defaults: {fg: {n: 1}}
)");
    VirtualClock clock;
    backend::HeadlessBackend backend;
    auto executor = std::make_shared<ThreadExecutor>(1, 1);
    RuntimeHostConfig config;
    config.theme_path = file.path();
    config.theme_poll_interval_ms = 1;
    config.theme_executor = executor;
    config.diagnostic_sink = [](std::string) {
        throw std::runtime_error("hostile diagnostic observer");
    };
    DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                std::move(config));

    EXPECT_FALSE(backend.initialized());
    EXPECT_EQ(host.styles().theme().name, "initial-file-theme");
    host.start();
    const std::uint64_t initial_frames = host.pipeline().frames_committed();

    file.write("schema: wrong/v1\nname: invalid\nversion: 1\n");
    clock.advance_ms(1);
    (void)host.run_cycle(); // timer submits bounded worker check
    wait_for_theme_worker(executor, 1);
    (void)host.run_cycle(); // internal completion reports, does not apply
    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_EQ(host.styles().theme().name, "initial-file-theme");
    EXPECT_EQ(host.styles().theme_epoch(), 0u);
    ASSERT_FALSE(host.diagnostics().empty());
    EXPECT_NE(std::find_if(host.diagnostics().begin(), host.diagnostics().end(),
                           [](const std::string& message) {
                               return message.find("AVC-THEME-STRUCTURE") !=
                                      std::string::npos;
                           }),
              host.diagnostics().end());

    file.write(R"(
schema: avui.theme/v1
name: recovered-file-theme
version: 1.0.1
defaults: {fg: {n: 2}}
)");
    clock.advance_ms(1);
    (void)host.run_cycle();
    wait_for_theme_worker(executor, 2);
    (void)host.run_cycle();
    EXPECT_EQ(host.application().state(), AppState::RUNNING);
    EXPECT_EQ(host.styles().theme().name, "recovered-file-theme");
    EXPECT_EQ(host.styles().theme_epoch(), 1u);
    clock.advance_ms(20); // make the target-fps frame deadline eligible
    (void)host.run_cycle();
    EXPECT_GT(host.pipeline().frames_committed(), initial_frames);

    EXPECT_NE(host.request_shutdown("theme reload test complete"),
              PostResult::Rejected);
    (void)host.run_cycle();
}

TEST(ConfigRuntimeHost, MissingInitialThemeFileFailsOffTerminalAsEnvironment) {
    RuntimeThemeFile file;
    VirtualClock clock;
    backend::HeadlessBackend backend;
    RuntimeHostConfig config;
    config.theme_path = file.path();
    try {
        DeclarativeRuntimeHost host(complete_plan(), backend, clock,
                                    std::move(config));
        FAIL() << "expected missing initial theme failure";
    } catch (const RuntimeHostError& error) {
        EXPECT_EQ(error.object_path(), "/themes");
        EXPECT_TRUE(error.environment_error());
    }
    EXPECT_FALSE(backend.initialized());
}

TEST(ConfigRuntimeHost, FailedFirstFrameRestoresBackendAndTerminates) {
    VirtualClock clock;
    backend::HeadlessBackend backend;
    backend.fail_next_commits(1);
    DeclarativeRuntimeHost host(complete_plan(), backend, clock);

    EXPECT_THROW(host.start(), RuntimeSessionError);
    EXPECT_TRUE(backend.shutdown_called());
    EXPECT_EQ(host.application().state(), AppState::TERMINATED);
    EXPECT_FALSE(host.providers().started());
    EXPECT_EQ(host.tree().mounted_count(), 0u);
}

} // namespace
} // namespace avui::config::test
