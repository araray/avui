// System dashboard — AVUI reference application (C++ realization).
//
// Table 16.14 row "System dashboard": Stack/Dock layout, gauges
// (ProgressBar) fed through live bindings, a rolling history list over a
// bounded keyed-list model, provider scheduling on a virtual clock, and the
// complete Table 7.20 freshness presentation set.
//
// Scenario families (declared for AVUI-DOC-013):
//   AC-RENDER — deterministic headless frames (AC-02 fixture shape)
//   AC-DATA   — provider lifecycle/freshness (AC-04) and keyed model ops
//   AC-PERF   — bounded retention with visible overflow (AC-11 fixture shape)
//
// The default `tour` scenario is fully deterministic: a VirtualClock scripts
// loading -> good -> degraded -> error -> recovered -> stale on the CPU lane,
// a memory lane with its own schedule, a flood step that overflows the
// bounded history model (drops visible and counted), and a final too-small
// resize round-trip. Run with --live for real SystemProvider snapshots on
// the system clock.
//
// Run (headless, deterministic):
//     system_dashboard
// Run (live system providers):
//     system_dashboard --live
// Verify against the committed stage fixture:
//     system_dashboard --check ../fixtures/system-dashboard-tour-stages.json
//
// Only public installed headers (AVUI::core) are used.
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <exception>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <memory>
#include <sstream>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/core/error.hpp>
#include <avui/data/binding.hpp>
#include <avui/data/command.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/models.hpp>
#include <avui/data/providers.hpp>
#include <avui/data/transforms.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/containers.hpp>
#include <avui/layout/engine.hpp>
#include <avui/layout/units.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/status_surfaces.hpp>

namespace {

using nlohmann::json;

constexpr const char* kAppId = "avui-reference-system-dashboard";
constexpr std::size_t kHistoryCapacity = 8;
const avui::Size kTooSmall{10, 3};
const avui::Size kFullSize{96, 24};

struct Stage {
    std::string name;
    std::string cpu_state;
    std::string memory_state;
    std::size_t history_size = 0;
    std::uint64_t dropped = 0;
};

// One telemetry gauge: a ProgressBar wrapped in a titled Frame.
std::pair<avui::widgets::ProgressBar*, avui::widgets::Frame*> make_gauge(
    const std::string& id, const std::string& title) {
    avui::WidgetConfig bar_config;
    bar_config.id = id;
    auto* gauge = new avui::widgets::ProgressBar(bar_config);
    gauge->set_range(0.0, 100.0);
    gauge->set_label(title + " use");
    avui::WidgetConfig frame_config;
    frame_config.id = id + "-frame";
    auto* frame = new avui::widgets::Frame(frame_config);
    frame->set_title(title);
    frame->set_padding(1);
    frame->add_child(std::unique_ptr<avui::Widget>(gauge));
    return {gauge, frame};
}

class Dashboard {
  public:
    explicit Dashboard(bool live) : live_(live) {
        backend_.initialize();
        pipeline_->set_sequence_source(
            [this] { return app_.next_sequence(); });
        pipeline_->set_style_engine(&styles_);
        router_.set_focus_manager(&focus_);

        avui::WidgetTree::Config tree_config;
        tree_config.queue = &app_.queue();
        tree_config.tag_index = &tag_index_;
        tree_config.style_engine = &styles_;
        tree_config.focus = &focus_;
        tree_config.pipeline = pipeline_.get();
        tree_config.scheduler = &app_.scheduler();
        tree_config.commands = &commands_;
        tree_config.router = &router_;
        tree_config.emitter = &emitter_;
        tree_config.parent_scope = &app_.root_scope();
        tree_config.address_prefix =
            std::string("avui://app/") + kAppId + "/view/main/widget/";
        tree_config.bindings = &engine_;
        tree_config.providers = &providers_;
        tree_ = std::make_unique<avui::WidgetTree>(std::move(tree_config));

        build_tree();
        wire_providers();
        root_ref_ = &tree_->mount_root(std::move(root_));
        pipeline_->set_layout_root(root_ref_, &layout_);
        app_.drain(4096);
        focus_.push_scope(avui::focus::ScopeConfig{"main", root_ref_},
                          "dashboard mount");
    }

    // The scripted Table 7.20 tour. Returns one Stage per observed point.
    std::vector<Stage> run_tour() {
        std::vector<Stage> stages;
        stages.push_back(stage("loading"));
        for (const char* id : {"cpu", "memory", "load", "history"}) {
            providers_.start(id);
        }
        advance(50);
        stages.push_back(stage("good"));
        advance(160);
        stages.push_back(stage("degraded"));
        advance(160);
        stages.push_back(stage("error-backoff"));
        advance(160);
        stages.push_back(stage("recovered"));
        advance(60);
        stages.push_back(stage("memory-error"));
        key("Right");
        key("Down");
        advance(10);
        stages.push_back(stage("focused+scrolled"));
        advance(900);
        stages.push_back(stage("stale"));
        backend_.resize(kTooSmall);
        app_.drain(4096);
        stages.push_back(stage("too-small"));
        backend_.resize(kFullSize);
        app_.drain(4096);
        advance(5);
        stages.push_back(stage("recovered-size"));
        return stages;
    }

    // One bounded real-time sweep of the live providers.
    std::vector<Stage> run_live() {
        using namespace std::chrono;
        for (const char* id : {"cpu", "memory", "load", "history"}) {
            providers_.start(id);
        }
        auto deadline = steady_clock::now() + milliseconds(2000);
        while (steady_clock::now() < deadline) {
            std::this_thread::sleep_for(milliseconds(200));
            clock_.advance_ms(200);
            app_.drain(4096);
            render();
        }
        refresh_status();
        render();
        Stage sweep;
        sweep.name = "live-sweep";
        sweep.cpu_state = state_of(cpu_bar_);
        sweep.memory_state = state_of(memory_bar_);
        sweep.history_size = history_model_->size();
        sweep.dropped = history_model_->buffer().dropped();
        return {sweep};
    }

    void shutdown() {
        providers_.shutdown();
        while (focus_.scope_depth() > 0) {
            if (!focus_.pop_scope("dashboard shutdown")) {
                break;
            }
        }
        tree_.reset();
        backend_.shutdown();
    }

    nlohmann::ordered_json stages_json(const std::vector<Stage>& stages,
                                        const char* scenario) const {
        // ordered_json keeps the documented key order so the stage fixture
        // is byte-identical to the Python realization's output.
        nlohmann::ordered_json out;
        out["application"] = kAppId;
        out["scenario"] = scenario;
        out["families"] = json::array({"AC-RENDER", "AC-DATA", "AC-PERF"});
        nlohmann::ordered_json items = nlohmann::ordered_json::array();
        for (const Stage& s : stages) {
            nlohmann::ordered_json item;
            item["name"] = s.name;
            item["cpu"] = s.cpu_state;
            item["memory"] = s.memory_state;
            item["history"] = s.history_size;
            item["dropped"] = s.dropped;
            items.push_back(std::move(item));
        }
        out["stages"] = std::move(items);
        return out;
    }

  private:
    void build_tree() {
        auto [cpu_bar, cpu_frame] = make_gauge("cpu", "CPU");
        auto [memory_bar, memory_frame] = make_gauge("memory", "Memory");
        auto [load_bar, load_frame] = make_gauge("load", "Load average");
        cpu_bar_ = cpu_bar;
        memory_bar_ = memory_bar;
        load_bar_ = load_bar;
        const std::string gauge_ids[3] = {"cpu", "memory", "load"};
        avui::widgets::ProgressBar* const bars[3] = {cpu_bar, memory_bar,
                                                     load_bar};
        for (std::size_t i = 0; i < 3; ++i) {
            widgets_.register_widget(gauge_ids[i], bars[i]);
            widgets_.expose(gauge_ids[i], "value",
                            avui::data::make_property_adapter(
                                bars[i]->value_property()));
        }

        auto gauges = std::make_unique<avui::widgets::Stack>(
            config_of("gauges"), avui::layout::Axis::Vertical);
        gauges->set_gap(1);
        gauges->add_child(std::unique_ptr<avui::Widget>(cpu_frame));
        gauges->add_child(std::unique_ptr<avui::Widget>(memory_frame));
        gauges->add_child(std::unique_ptr<avui::Widget>(load_frame));

        auto history_model =
            std::make_unique<avui::data::KeyedListModel>("history", "seq",
                                                         kHistoryCapacity);
        history_model_ = history_model.get();
        models_.add(std::move(history_model));
        auto history = std::make_unique<avui::widgets::ListView>(
            config_of("history-list"), *history_model_);
        history->set_selection_mode(avui::widgets::ListSelectionMode::None);
        history->set_sort_mode(avui::widgets::ListSortMode::Natural);
        history->set_show_count(true);
        history->set_empty_text("no samples yet");
        history_list_ = history.get();
        auto history_frame = std::make_unique<avui::widgets::Frame>(
            config_of("history-frame"));
        history_frame->set_title("Sample history (bounded)");
        history_frame->set_footer("capacity " +
                                  std::to_string(kHistoryCapacity) +
                                  " - overflow drops are counted");
        history_frame->set_padding(1);
        history_frame->add_child(std::move(history));

        auto workspace = std::make_unique<avui::widgets::SplitPane>(
            config_of("workspace"), avui::layout::Axis::Horizontal);
        workspace->set_weights({1, 1});
        workspace->set_minima({30, 34});
        workspace->add_child(std::move(gauges));
        workspace->add_child(std::move(history_frame));

        auto title = std::make_unique<avui::widgets::Label>(config_of("title"));
        title->set_text("AVUI system dashboard - scheduled providers, live freshness");
        title->set_align(avui::widgets::LabelAlign::Center);

        status_ = new avui::widgets::StatusBar(config_of("status"));
        status_->set_fields(json::array({
            json{{"id", "cpu"}, {"text", "cpu ..."}, {"width", "auto"}},
            json{{"id", "memory"}, {"text", "memory ..."}, {"width", "auto"}},
            json{{"id", "drops"}, {"text", "drops 0"}, {"width", "auto"}},
            json{{"id", "clock"}, {"text", "t=0ms"}, {"width", "flex"},
                 {"align", "right"}},
        }));

        auto root = std::make_unique<avui::widgets::Dock>(config_of("root"));
        root->set_edges({avui::layout::DockEdge::Top,
                         avui::layout::DockEdge::Fill,
                         avui::layout::DockEdge::Bottom});
        root->set_extents({avui::layout::Length::cells(1),
                           avui::layout::Length::fill(),
                           avui::layout::Length::cells(1)});
        root->add_child(std::move(title));
        root->add_child(std::move(workspace));
        root->add_child(std::unique_ptr<avui::Widget>(status_));
        root_ = std::move(root);
    }

    void wire_providers() {
        std::vector<std::unique_ptr<avui::data::Provider>> made;
        if (live_) {
            avui::data::ProviderConfig cpu_config;
            cpu_config.id = "cpu";
            cpu_config.interval_ms = 200;
            cpu_config.stale_after_ms = 1000;
            made.push_back(std::make_unique<avui::data::SystemProvider>(
                cpu_config, avui::data::SystemSpec{
                                avui::data::SystemMetric::Cpu}));
            avui::data::ProviderConfig memory_config;
            memory_config.id = "memory";
            memory_config.interval_ms = 500;
            memory_config.stale_after_ms = 2000;
            made.push_back(std::make_unique<avui::data::SystemProvider>(
                memory_config, avui::data::SystemSpec{
                                  avui::data::SystemMetric::Memory}));
            avui::data::ProviderConfig load_config;
            load_config.id = "load";
            load_config.interval_ms = 1000;
            load_config.stale_after_ms = 4000;
            made.push_back(std::make_unique<avui::data::SystemProvider>(
                load_config, avui::data::SystemSpec{
                                avui::data::SystemMetric::LoadAverage}));
            avui::data::ProviderConfig history_config;
            history_config.id = "history";
            history_config.interval_ms = 250;
            made.push_back(std::make_unique<avui::data::TimerProvider>(
                history_config));
        } else {
            // CPU lane (Table 7.20 walk): good -> degraded (partial data,
            // last-good retained) -> error (retry backoff keeps DEGRADED,
            // last-good still retained) -> recovered.
            avui::data::ProviderConfig cpu_config;
            cpu_config.id = "cpu";
            cpu_config.stale_after_ms = 1000;
            std::vector<avui::data::TestStep> cpu_steps;
            avui::data::TestStep cpu_good;
            cpu_good.delay_ms = 5;
            cpu_good.value = json{{"percent", 62.0}};
            cpu_steps.push_back(cpu_good);
            avui::data::TestStep cpu_degraded;
            cpu_degraded.delay_ms = 160;
            cpu_degraded.kind = avui::data::TestStep::Kind::EmitDegraded;
            cpu_degraded.value = json{{"percent", 41.0}};
            cpu_degraded.malformed = 1;
            cpu_steps.push_back(cpu_degraded);
            avui::data::TestStep cpu_error;
            cpu_error.delay_ms = 160;
            cpu_error.kind = avui::data::TestStep::Kind::EmitError;
            cpu_error.error = "cpu sensor unavailable";
            cpu_steps.push_back(cpu_error);
            avui::data::TestStep cpu_recover;
            cpu_recover.delay_ms = 160;
            cpu_recover.value = json{{"percent", 55.5}};
            cpu_steps.push_back(cpu_recover);
            made.push_back(std::make_unique<avui::data::TestProvider>(
                cpu_config, std::move(cpu_steps)));

            // Memory lane: a good sample, then a hard failure whose retry
            // budget is one, so the provider itself reaches FAILED and the
            // gauge shows the distinct error presentation (last-good kept).
            avui::data::ProviderConfig memory_config;
            memory_config.id = "memory";
            memory_config.stale_after_ms = 30000;
            memory_config.retry.max = 1;
            std::vector<avui::data::TestStep> memory_steps;
            avui::data::TestStep m1;
            m1.delay_ms = 10;
            m1.value = json{{"percent", 71.0}};
            memory_steps.push_back(m1);
            avui::data::TestStep m2;
            m2.delay_ms = 330;
            m2.value = json{{"percent", 73.5}};
            memory_steps.push_back(m2);
            avui::data::TestStep m3;
            m3.delay_ms = 170;
            m3.kind = avui::data::TestStep::Kind::EmitError;
            m3.error = "meminfo read failed";
            memory_steps.push_back(m3);
            made.push_back(std::make_unique<avui::data::TestProvider>(
                memory_config, std::move(memory_steps)));

            avui::data::ProviderConfig load_config;
            load_config.id = "load";
            made.push_back(std::make_unique<avui::data::StaticProvider>(
                load_config, json{{"percent", 12.5}}));

            // A scheduled push provider: monotonic ticks on the virtual
            // clock. The bounded keyed-list model keeps the newest
            // kHistoryCapacity samples and counts every drop, so sustained
            // scheduling makes retention and overflow visible (AC-PERF).
            avui::data::ProviderConfig history_config;
            history_config.id = "history";
            history_config.interval_ms = 50;
            made.push_back(std::make_unique<avui::data::TimerProvider>(
                history_config));
        }
        for (auto& provider : made) {
            providers_.add(std::move(provider));
        }

        for (const char* name : {"cpu", "load"}) {
            avui::data::BindingDeclaration decl;
            decl.id = std::string(name) + "-gauge";
            decl.source = std::string("provider:") + name + ".percent";
            decl.target = std::string("widget:") + name + ".value";
            decl.type = "number";
            decl.stale_after = 0.8;
            engine_.add(std::move(decl));
        }
        // Memory keeps the default KeepLastGood error policy; the FAILED
        // provider state drives the error presentation through the Table
        // 7.20 freshness projection.
        avui::data::BindingDeclaration memory_decl;
        memory_decl.id = "memory-gauge";
        memory_decl.source = "provider:memory.percent";
        memory_decl.target = "widget:memory.value";
        memory_decl.type = "number";
        memory_decl.stale_after = 2.5;
        engine_.add(std::move(memory_decl));

        // A registered runtime transform shapes each tick into the model's
        // record contract (registered transforms are the public path).
        transforms_->add(
            "history_line",
            [](const json& input, const json&) {
                if (!input.is_object() || !input.contains("tick")) {
                    return avui::data::TransformResult::failure(
                        "history_line expects a timer tick record");
                }
                std::int64_t stamp = 0;
                if (input.contains("timestamp_ms") &&
                    input.at("timestamp_ms").is_number_integer()) {
                    stamp = input.at("timestamp_ms").get<std::int64_t>();
                }
                return avui::data::TransformResult::success(json::array(
                    {json{{"seq", input.at("tick")},
                          {"text", "tick " +
                                       input.at("tick").dump() + " @ " +
                                       std::to_string(stamp) + "ms"}}}));
            },
            "shape a timer tick into a history record");
        avui::data::BindingDeclaration feed;
        feed.id = "history-feed";
        feed.source = "provider:history";
        feed.target = "model:" + history_model_->id();
        feed.transform = {"history_line"};
        feed.merge = avui::data::MergePolicy::Upsert;
        engine_.add(std::move(feed));
    }

    bool render() {
        const auto frame = pipeline_->render_frame();
        return frame.has_value() && frame->commit_succeeded;
    }

    static std::string state_of(const avui::DataWidget* widget) {
        return avui::to_string(widget->presentation_state());
    }

    void refresh_status() {
        status_->set_field_text("cpu", "cpu " + state_of(cpu_bar_));
        status_->set_field_text("memory", "mem " + state_of(memory_bar_));
        status_->set_field_text(
            "drops", "history " + std::to_string(history_model_->size()) +
                         "/" + std::to_string(kHistoryCapacity) + " drops " +
                         std::to_string(history_model_->buffer().dropped()));
        status_->set_field_text("clock",
                                "t=" + std::to_string(clock_.now_ms()) + "ms");
    }

    // The scheduler fires at most one periodic tick per queue drain, so
    // virtual time advances in tick-sized steps with a drain after each —
    // every scheduled event is observed, never coalesced away.
    void advance(std::int64_t milliseconds) {
        std::int64_t remaining = milliseconds;
        while (remaining > 0) {
            const std::int64_t step = std::min<std::int64_t>(remaining, 50);
            clock_.advance_ms(step);
            app_.drain(65536);
            remaining -= step;
        }
        render();
    }

    Stage stage(const char* name) {
        refresh_status();
        // Force a deterministic full-repair frame so every observed stage
        // commits exactly once, independent of the rate cap.
        pipeline_->request_full_repair();
        const auto frame = pipeline_->render_frame_now();
        if (!frame.has_value() || !frame->commit_succeeded) {
            throw std::runtime_error(std::string("stage ") + name +
                                     " did not commit a frame");
        }
        Stage observed;
        observed.name = name;
        observed.cpu_state = state_of(cpu_bar_);
        observed.memory_state = state_of(memory_bar_);
        observed.history_size = history_model_->size();
        observed.dropped = history_model_->buffer().dropped();
        return observed;
    }

    void key(const char* value) {
        avui::Event event = emitter_.emit(
            "input.key.pressed", json{{"key", value}, {"repeat", false}});
        router_.dispatch_input(event);
        app_.drain(4096);
    }

    static avui::WidgetConfig config_of(const std::string& id) {
        avui::WidgetConfig config;
        config.id = id;
        return config;
    }

    static avui::render::PipelineConfig make_pipeline_config() {
        avui::render::PipelineConfig config;
        config.min_size = avui::Size{20, 5};
        return config;
    }

    static avui::style::CompiledTheme make_theme() {
        avui::style::Theme theme;
        theme.name = "reference";
        theme.version = "1.0.0";
        avui::tags::TypeRegistry types;
        for (const char* type :
             {"View", "Stack", "Dock", "SplitPane", "Frame", "Label",
              "ProgressBar", "ListView", "StatusBar"}) {
            (void)types.register_type(type);
        }
        avui::style::ThemeCompileResult result =
            avui::style::compile_theme(theme, &types);
        if (!result.ok()) {
            throw std::runtime_error("reference theme failed to compile");
        }
        return std::move(*result.theme);
    }

    static avui::backend::CapabilityProfile make_caps() {
        avui::backend::CapabilityProfile profile;
        profile.color.level = avui::ColorLevel::TrueColor;
        profile.unicode.utf8 = true;
        return profile;
    }

    bool live_;
    avui::VirtualClock clock_;
    avui::Application app_{kAppId, clock_};
    avui::backend::HeadlessBackend backend_{
        avui::backend::HeadlessBackend::Config{kFullSize, "system-dashboard"}};
    avui::render::PipelineConfig pipeline_config_;
    std::unique_ptr<avui::render::FramePipeline> pipeline_ =
        std::make_unique<avui::render::FramePipeline>(backend_, clock_,
                                                      make_pipeline_config());
    // No layout minimum of its own: the pipeline-level too-small gate owns
    // the viewport floor, mirroring the Python realization.
    avui::layout::LayoutEngine layout_{
        avui::layout::LayoutEngine::Config{4, std::nullopt}};
    avui::tags::TagIndex tag_index_;
    avui::style::CompiledTheme theme_ = make_theme();
    avui::style::StyleEngine styles_{theme_, make_caps()};
    avui::EventEmitter emitter_{[this] { return app_.next_sequence(); },
                                clock_,
                                std::string(kAppId) + ":driver"};
    avui::commands::CommandRegistry commands_{emitter_};
    avui::focus::FocusManager focus_{emitter_};
    avui::events::Router router_{emitter_, commands_};
    avui::data::ProviderManager providers_{app_};
    avui::data::ModelRegistry models_{app_};
    avui::data::WidgetBindingRegistry widgets_;
    std::shared_ptr<avui::data::TransformRegistry> transforms_ =
        avui::data::TransformRegistry::with_builtins();
    avui::data::BindingEngine engine_{
        app_,
        avui::data::BindingContext{&providers_, &models_, &widgets_},
        transforms_};
    std::unique_ptr<avui::WidgetTree> tree_;

    std::unique_ptr<avui::Widget> root_;
    avui::Widget* root_ref_ = nullptr;
    avui::widgets::ProgressBar* cpu_bar_ = nullptr;
    avui::widgets::ProgressBar* memory_bar_ = nullptr;
    avui::widgets::ProgressBar* load_bar_ = nullptr;
    avui::widgets::ListView* history_list_ = nullptr;
    avui::data::KeyedListModel* history_model_ = nullptr;
    avui::widgets::StatusBar* status_ = nullptr;
};

int run(int argc, char** argv) {
    bool live = false;
    bool json_output = false;
    std::string check_path;
    for (int i = 1; i < argc; ++i) {
        const std::string_view arg = argv[i];
        if (arg == "--live") {
            live = true;
        } else if (arg == "--format" && i + 1 < argc) {
            json_output = std::string_view(argv[++i]) == "json";
        } else if (arg == "--check" && i + 1 < argc) {
            check_path = argv[++i];
        } else {
            std::cerr << "usage: system_dashboard [--live] [--format "
                         "text|json] [--check FIXTURE]\n";
            return 2;
        }
    }

    Dashboard dashboard(live);
    std::vector<Stage> stages;
    try {
        stages = live ? dashboard.run_live() : dashboard.run_tour();
    } catch (...) {
        dashboard.shutdown();
        throw;
    }
    const nlohmann::ordered_json report =
        dashboard.stages_json(stages, live ? "live" : "tour");
    dashboard.shutdown();

    if (!check_path.empty()) {
        std::ifstream fixture_stream(check_path);
        if (!fixture_stream) {
            std::cerr << "system_dashboard: cannot open fixture " << check_path
                      << "\n";
            return 2;
        }
        nlohmann::ordered_json fixture;
        try {
            fixture_stream >> fixture;
        } catch (const std::exception& error) {
            std::cerr << "system_dashboard: fixture parse failed: "
                      << error.what() << "\n";
            return 2;
        }
        if (fixture != report) {
            std::cerr << "system_dashboard: stage fixture mismatch\n--- expected:\n"
                      << fixture.dump(2) << "\n--- observed:\n"
                      << report.dump(2) << "\n";
            return 1;
        }
        std::cout << "system_dashboard: stage fixture verified ("
                  << stages.size() << " stages)\n";
        return 0;
    }

    if (json_output) {
        std::cout << report.dump(2) << '\n';
    } else {
        for (const Stage& s : stages) {
            std::cout << "--- stage: " << s.name << " (cpu=" << s.cpu_state
                      << " memory=" << s.memory_state << ")\n";
        }
        std::cout << "tour complete\n";
    }
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    try {
        return run(argc, argv);
    } catch (const avui::Error& error) {
        std::cerr << "system_dashboard: " << error.what() << "\n";
        return 1;
    } catch (const std::exception& error) {
        std::cerr << "system_dashboard: unexpected failure: " << error.what()
                  << "\n";
        return 1;
    }
}
