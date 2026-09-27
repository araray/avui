// Log viewer — AVUI reference application (C++ realization).
//
// Table 16.14 row "Log viewer": a bounded stream model fed by a scheduled
// provider, a virtualized ListView with budget-bounded regex filtering, the
// eviction marker under sustained flood, and safe export with redaction.
//
// Scenario families (declared for AVUI-DOC-013):
//   AC-DATA — stream model retention/overflow (AC-07/AC-11 fixture shapes)
//   AC-SEC  — regex budgets (AVUI-DAT-021/022) and export redaction
//             (AVUI-SER-014..018)
//
// The default `tour` scenario is fully deterministic on a VirtualClock:
// empty -> loading -> streaming -> regex filter -> budget-exceeded filter
// (the bounded regex aborts a catastrophic pattern instead of hanging) ->
// flood overflow with counted drops -> health provider degraded -> scrolled
// off tail (eviction marker) -> too-small -> recovered -> export.
//
// Run (headless, deterministic):
//     log_viewer
// Export the bounded stream:
//     log_viewer --export out.csv
// Verify against the committed stage fixture:
//     log_viewer --check ../fixtures/log-viewer-tour-stages.json
//
// Only public installed headers (AVUI::core) are used.
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <iomanip>
#include <cstdint>
#include <exception>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <memory>
#include <mutex>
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
#include <avui/data/manager.hpp>
#include <avui/data/models.hpp>
#include <avui/data/providers.hpp>
#include <avui/data/transforms.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/containers.hpp>
#include <avui/layout/engine.hpp>
#include <avui/layout/units.hpp>
#include <avui/persistence/export.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/status_surfaces.hpp>

namespace {

using nlohmann::json;

constexpr const char* kAppId = "avui-reference-log-viewer";
constexpr std::size_t kStreamCapacity = 24;
constexpr std::int64_t kFeedIntervalMs = 10;
const avui::Size kTooSmall{10, 3};
const avui::Size kFullSize{96, 24};

const char* const kLevels[] = {"INFO", "INFO", "WARN", "ERROR", "DEBUG"};
const char* const kComponents[] = {"auth", "sync", "storage", "net", "worker"};

// A catastrophic-but-supported pattern: bounded regex evaluation must abort
// with the run-level "pattern too slow" error rather than hang (AVUI-DAT-022).
constexpr const char* kHostilePattern = "^(a+)+b";
std::string hostile_subject() { return std::string(1200, 'a'); }

// The deterministic record emitted for timer tick `tick`.
json record_for(std::int64_t tick) {
    const std::string level = kLevels[tick % 5];
    const std::string component = kComponents[tick % 5];
    json record;
    record["seq"] = tick;
    record["level"] = level;
    record["component"] = component;
    std::ostringstream text;
    text << std::setw(4) << std::setfill('0') << tick << " [" << component
         << "] " << level << " message #" << tick;
    record["text"] = text.str();
    if (tick % 7 == 3) {
        // Secret-bearing lines prove export redaction (AVUI-SER-016).
        record["token"] = "secret-" + std::to_string(tick);
    }
    if (tick == 2) {
        // One adversarial line: under a catastrophic filter pattern the
        // bounded engine aborts instead of hanging (AVUI-DAT-022).
        record["text"] = hostile_subject();
    }
    return record;
}

struct Stage {
    std::string name;
    std::size_t visible = 0;
    std::size_t retained = 0;
    std::uint64_t dropped = 0;
    std::string filter;
    std::string filter_error;
    std::string provider_state;
    std::string health_text;
};

class LogViewer {
  public:
    LogViewer() {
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

        build_models();
        build_tree();
        wire_providers();
        root_ref_ = &tree_->mount_root(std::move(root_));
        pipeline_->set_layout_root(root_ref_, &layout_);
        app_.drain(4096);
        focus_.push_scope(avui::focus::ScopeConfig{"main", root_ref_},
                          "viewer mount");
    }

    std::pair<std::vector<Stage>, nlohmann::ordered_json> run_tour() {
        std::vector<Stage> stages;
        stages.push_back(stage("empty"));
        for (const char* id : {"feed", "health"}) {
            providers_.start(id);
        }
        stages.push_back(stage("loading"));
        advance(120);
        stages.push_back(stage("streaming"));
        list_view_->set_filter("ERROR|token");
        advance(60);
        stages.push_back(stage("filtered"));
        list_view_->set_filter(kHostilePattern);
        advance(10);
        stages.push_back(stage("budget-exceeded"));
        list_view_->clear_filter();
        advance(100);
        stages.push_back(stage("health-degraded"));
        advance(400);
        stages.push_back(stage("flood"));
        key("PageUp");
        advance(20);
        stages.push_back(stage("scrolled-top"));
        backend_.resize(kTooSmall);
        app_.drain(4096);
        stages.push_back(stage("too-small"));
        backend_.resize(kFullSize);
        app_.drain(4096);
        advance(5);
        stages.push_back(stage("recovered"));
        return {std::move(stages), export_all()};
    }

    void shutdown() {
        providers_.shutdown();
        while (focus_.scope_depth() > 0) {
            if (!focus_.pop_scope("viewer shutdown")) {
                break;
            }
        }
        tree_.reset();
        backend_.shutdown();
    }

    nlohmann::ordered_json stages_json(
        const std::vector<Stage>& stages,
        const nlohmann::ordered_json& export_summary) const {
        // ordered_json keeps the documented key order so the stage fixture
        // is byte-identical to the Python realization's output.
        nlohmann::ordered_json out;
        out["application"] = kAppId;
        out["scenario"] = "tour";
        out["families"] = json::array({"AC-DATA", "AC-SEC"});
        nlohmann::ordered_json items = nlohmann::ordered_json::array();
        for (const Stage& s : stages) {
            nlohmann::ordered_json item;
            item["name"] = s.name;
            item["visible"] = s.visible;
            item["retained"] = s.retained;
            item["dropped"] = s.dropped;
            item["filter"] = s.filter;
            item["filter_error"] = s.filter_error;
            item["provider"] = s.provider_state;
            item["health"] = s.health_text;
            items.push_back(std::move(item));
        }
        out["stages"] = std::move(items);
        out["export"] = export_summary;
        return out;
    }

  private:
    void build_models() {
        auto stream = std::make_unique<avui::data::StreamModel>(
            "events", "seq", kStreamCapacity);
        stream_ = stream.get();
        models_.add(std::move(stream));
        auto view = std::make_unique<avui::data::KeyedListModel>(
            "view", "seq", kStreamCapacity);
        view_model_ = view.get();
        models_.add(std::move(view));
    }

    void build_tree() {
        status_ = new avui::widgets::StatusBar(config_of("status"));
        status_->set_fields(json::array({
            json{{"id", "health"}, {"text", "health ..."}, {"width", "auto"}},
            json{{"id", "match"}, {"text", "match 0"}, {"width", "auto"}},
            json{{"id", "drops"}, {"text", "drops 0"}, {"width", "auto"}},
            json{{"id", "clock"}, {"text", "t=0ms"}, {"width", "flex"},
                 {"align", "right"}},
        }));

        auto list_view = std::make_unique<avui::widgets::ListView>(
            config_of("events-list"), *view_model_);
        list_view->set_filter_mode(avui::widgets::ListFilterMode::Regex);
        list_view->set_empty_text("no events captured yet");
        list_view->set_show_count(true);
        list_view_ = list_view.get();
        auto frame = std::make_unique<avui::widgets::Frame>(
            config_of("events-frame"));
        frame->set_title("Event stream (bounded, regex filter /)");
        frame->set_footer("capacity " + std::to_string(kStreamCapacity) +
                          " - dropped oldest are counted");
        frame->set_padding(1);
        frame->add_child(std::move(list_view));

        auto title = std::make_unique<avui::widgets::Label>(config_of("title"));
        title->set_text(
            "AVUI log viewer - stream model, budgeted regex, safe export");
        title->set_align(avui::widgets::LabelAlign::Center);

        health_ = new avui::widgets::Label(config_of("health"));
        health_->set_text("health: starting");

        auto root = std::make_unique<avui::widgets::Dock>(config_of("root"));
        root->set_edges({avui::layout::DockEdge::Top, avui::layout::DockEdge::Top,
                         avui::layout::DockEdge::Fill,
                         avui::layout::DockEdge::Bottom});
        root->set_extents({avui::layout::Length::cells(1),
                           avui::layout::Length::cells(1),
                           avui::layout::Length::fill(),
                           avui::layout::Length::cells(1)});
        root->add_child(std::move(title));
        root->add_child(std::unique_ptr<avui::Widget>(health_));
        root->add_child(std::move(frame));
        root->add_child(std::unique_ptr<avui::Widget>(status_));
        root_ = std::move(root);
    }

    void wire_providers() {
        avui::data::ProviderConfig feed_config;
        feed_config.id = "feed";
        feed_config.interval_ms = kFeedIntervalMs;
        providers_.add(std::make_unique<avui::data::TimerProvider>(feed_config));

        // The health lane scripts the provider FSM (AC-04 shapes): good ->
        // degraded -> error (retry budget one) alongside the live feed.
        avui::data::ProviderConfig health_config;
        health_config.id = "health";
        health_config.stale_after_ms = 600;
        health_config.retry.max = 1;
        std::vector<avui::data::TestStep> steps;
        avui::data::TestStep good;
        good.delay_ms = 5;
        good.value = json{{"state", "good"}};
        steps.push_back(good);
        avui::data::TestStep degraded;
        degraded.delay_ms = 250;
        degraded.kind = avui::data::TestStep::Kind::EmitDegraded;
        degraded.value = json{{"state", "degraded"}};
        degraded.malformed = 1;
        steps.push_back(degraded);
        avui::data::TestStep failed;
        failed.delay_ms = 200;
        failed.kind = avui::data::TestStep::Kind::EmitError;
        failed.error = "collector pipeline stalled";
        steps.push_back(failed);
        avui::data::TestStep recovered;
        recovered.delay_ms = 200;
        recovered.value = json{{"state", "recovered"}};
        steps.push_back(recovered);
        providers_.add(std::make_unique<avui::data::TestProvider>(
            health_config, std::move(steps)));

        widgets_.register_widget("health", health_);
        widgets_.expose(
            "health", "text",
            avui::data::make_property_adapter(health_->text_property()));
        avui::data::BindingDeclaration health_binding;
        health_binding.id = "health-state";
        health_binding.source = "provider:health.state";
        health_binding.target = "widget:health.text";
        health_binding.type = "string";
        health_binding.stale_after = 0.5;
        engine_.add(std::move(health_binding));

        transforms_->add(
            "log_record",
            [](const json& input, const json&) {
                if (!input.is_object() || !input.contains("tick")) {
                    return avui::data::TransformResult::failure(
                        "log_record expects a timer tick record");
                }
                return avui::data::TransformResult::success(
                    json::array({record_for(
                        input.at("tick").get<std::int64_t>())}));
            },
            "shape a timer tick into a bounded log record");
        avui::data::BindingDeclaration stream_feed;
        stream_feed.id = "stream-feed";
        stream_feed.source = "provider:feed";
        stream_feed.target = "model:" + stream_->id();
        stream_feed.transform = {"log_record"};
        stream_feed.merge = avui::data::MergePolicy::Append;
        engine_.add(std::move(stream_feed));
        avui::data::BindingDeclaration view_feed;
        view_feed.id = "view-feed";
        view_feed.source = "provider:feed";
        view_feed.target = "model:" + view_model_->id();
        view_feed.transform = {"log_record"};
        view_feed.merge = avui::data::MergePolicy::Upsert;
        engine_.add(std::move(view_feed));
    }

    bool render() {
        const auto frame = pipeline_->render_frame();
        return frame.has_value() && frame->commit_succeeded;
    }

    void refresh_status() {
        status_->set_field_text("match",
                                "match " +
                                    std::to_string(list_view_
                                                       ->visible_item_count()));
        status_->set_field_text(
            "drops", "stream " + std::to_string(stream_->size()) + "/" +
                         std::to_string(kStreamCapacity) + " drops " +
                         std::to_string(stream_->buffer().dropped()));
        status_->set_field_text("clock",
                                "t=" + std::to_string(clock_.now_ms()) + "ms");
    }

    void advance(std::int64_t milliseconds) {
        std::int64_t remaining = milliseconds;
        while (remaining > 0) {
            const std::int64_t step = std::min<std::int64_t>(remaining,
                                                             kFeedIntervalMs);
            clock_.advance_ms(step);
            app_.drain(65536);
            remaining -= step;
        }
        render();
    }

    Stage stage(const char* name) {
        refresh_status();
        pipeline_->request_full_repair();
        const auto frame = pipeline_->render_frame_now();
        if (!frame.has_value() || !frame->commit_succeeded) {
            throw std::runtime_error(std::string("stage ") + name +
                                     " did not commit a frame");
        }
        Stage observed;
        observed.name = name;
        observed.visible = list_view_->visible_item_count();
        observed.retained = stream_->size();
        observed.dropped = stream_->buffer().dropped();
        observed.filter = list_view_->filter();
        observed.filter_error = list_view_->filter_error();
        const avui::data::Provider* health = providers_.lookup("health");
        observed.provider_state =
            health == nullptr
                ? "unknown"
                : avui::data::to_string(health->state());
        observed.health_text = health_->text();
        return observed;
    }

    void key(const char* value) {
        avui::Event event = emitter_.emit(
            "input.key.pressed", json{{"key", value}, {"repeat", false}});
        router_.dispatch_input(event);
        app_.drain(4096);
    }

    // Snapshot the bounded stream through the safe export service into a
    // temporary destination; content is deterministic, the path is not.
    nlohmann::ordered_json export_all() {
        const auto directory = std::filesystem::temp_directory_path() /
                               "avui-log-viewer-cpp";
        std::filesystem::create_directories(directory);
        const auto destination = directory / "events.csv";

        avui::persistence::ExportDataset dataset;
        json records = json::array();
        for (std::size_t index = 0; index < stream_->size(); ++index) {
            records.push_back(stream_->buffer().at(index).record);
        }
        dataset.records = std::move(records);
        dataset.columns = {"seq", "level", "component", "text", "token"};

        avui::persistence::ExportRequest request;
        request.format = avui::persistence::ExportFormat::Csv;
        request.destination = destination;
        request.scope = avui::persistence::ExportScope::All;
        request.force = true;

        std::mutex mutex;
        std::condition_variable done;
        // ordered_json fixes the summary key order to the Python realization.
        nlohmann::ordered_json outcome;
        bool completed = false;
        avui::persistence::ExportService service;
        avui::persistence::ExportStart start = service.start(
            std::move(request), std::move(dataset), "log-viewer-export",
            [&](avui::persistence::ExportOperationResult result) {
                std::lock_guard<std::mutex> guard(mutex);
                nlohmann::ordered_json summary;
                summary["status"] = result.status;
                if (result.result.has_value()) {
                    summary["rows"] = result.result->row_count;
                    summary["redacted"] =
                        result.result->redaction.values_redacted;
                    summary["excluded"] =
                        result.result->redaction.fields_excluded;
                }
                outcome = std::move(summary);
                completed = true;
                done.notify_all();
            });
        if (start.terminal.has_value()) {
            service.close();
            std::error_code ignored;
            std::filesystem::remove_all(directory, ignored);
            return nlohmann::ordered_json{{"status", start.terminal->status}};
        }
        std::unique_lock<std::mutex> guard(mutex);
        const bool finished =
            done.wait_for(guard, std::chrono::seconds(10),
                          [&] { return completed; });
        guard.unlock();
        service.close();
        std::error_code ignored;
        std::filesystem::remove_all(directory, ignored);
        if (!finished) {
            return nlohmann::ordered_json{{"status", "timeout"}};
        }
        return outcome;
    }

    static avui::WidgetConfig config_of(const std::string& id) {
        avui::WidgetConfig config;
        config.id = id;
        return config;
    }

    static avui::style::CompiledTheme make_theme() {
        avui::style::Theme theme;
        theme.name = "reference";
        theme.version = "1.0.0";
        avui::tags::TypeRegistry types;
        for (const char* type :
             {"View", "Dock", "Frame", "Label", "ListView", "StatusBar"}) {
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

    static avui::render::PipelineConfig make_pipeline_config() {
        avui::render::PipelineConfig config;
        config.min_size = avui::Size{20, 5};
        return config;
    }

    avui::VirtualClock clock_;
    avui::Application app_{kAppId, clock_};
    avui::backend::HeadlessBackend backend_{
        avui::backend::HeadlessBackend::Config{kFullSize, "log-viewer"}};
    std::unique_ptr<avui::render::FramePipeline> pipeline_ =
        std::make_unique<avui::render::FramePipeline>(backend_, clock_,
                                                      make_pipeline_config());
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
    avui::widgets::ListView* list_view_ = nullptr;
    avui::widgets::Label* health_ = nullptr;
    avui::widgets::StatusBar* status_ = nullptr;
    avui::data::StreamModel* stream_ = nullptr;
    avui::data::KeyedListModel* view_model_ = nullptr;
};

int run(int argc, char** argv) {
    std::string check_path;
    bool json_output = false;
    for (int i = 1; i < argc; ++i) {
        const std::string_view arg = argv[i];
        if (arg == "--format" && i + 1 < argc) {
            json_output = std::string_view(argv[++i]) == "json";
        } else if (arg == "--check" && i + 1 < argc) {
            check_path = argv[++i];
        } else {
            std::cerr << "usage: log_viewer [--format text|json] "
                         "[--check FIXTURE]\n";
            return 2;
        }
    }

    LogViewer viewer;
    std::vector<Stage> stages;
    nlohmann::ordered_json export_summary;
    try {
        auto result = viewer.run_tour();
        stages = std::move(result.first);
        export_summary = std::move(result.second);
    } catch (...) {
        viewer.shutdown();
        throw;
    }
    const nlohmann::ordered_json report =
        viewer.stages_json(stages, export_summary);
    viewer.shutdown();

    if (!check_path.empty()) {
        std::ifstream fixture_stream(check_path);
        if (!fixture_stream) {
            std::cerr << "log_viewer: cannot open fixture " << check_path
                      << "\n";
            return 2;
        }
        nlohmann::ordered_json fixture;
        try {
            fixture_stream >> fixture;
        } catch (const std::exception& error) {
            std::cerr << "log_viewer: fixture parse failed: " << error.what()
                      << "\n";
            return 2;
        }
        if (fixture != report) {
            std::cerr << "log_viewer: stage fixture mismatch\n--- expected:\n"
                      << fixture.dump(2) << "\n--- observed:\n"
                      << report.dump(2) << "\n";
            return 1;
        }
        std::cout << "log_viewer: stage fixture verified (" << stages.size()
                  << " stages)\n";
        return 0;
    }

    if (json_output) {
        std::cout << report.dump(2) << '\n';
    } else {
        for (const Stage& s : stages) {
            std::cout << "--- stage: " << s.name << " (visible=" << s.visible
                      << " retained=" << s.retained << " dropped=" << s.dropped
                      << " provider=" << s.provider_state << ")\n";
        }
        std::cout << "export: " << export_summary.dump() << '\n';
        std::cout << "tour complete\n";
    }
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    try {
        return run(argc, argv);
    } catch (const avui::Error& error) {
        std::cerr << "log_viewer: " << error.what() << "\n";
        return 1;
    } catch (const std::exception& error) {
        std::cerr << "log_viewer: unexpected failure: " << error.what() << "\n";
        return 1;
    }
}
