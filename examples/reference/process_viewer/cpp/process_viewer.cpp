// Process viewer — AVUI reference application (C++ realization).
//
// Table 16.14 row "Process viewer": a Table over a keyed TableModel with
// multi-column sorting and filtering, selection/cursor stability across
// sort/filter/replace, and cancellation of slow probes (probe timeout with
// the kill sequence, plus explicit mid-flight provider cancellation).
//
// Scenario families (declared for AVUI-DOC-013):
//   AC-DATA  — keyed model replace/upsert stability (AC-07 shapes)
//   AC-INPUT — keyboard cursor/selection interaction (AC-05 shapes)
//
// The default `tour` scenario is fully deterministic on a VirtualClock:
// empty -> loading -> populated -> sorted -> selected -> re-sorted
// (selection keys and cursor identity unchanged) -> filtered ->
// degraded snapshot -> probe timeout (kill sequence, error state) ->
// recovered -> stale -> cancelled mid-flight (explicit stop, rows
// retained) -> too-small -> recovered.
//
// Run (headless, deterministic):
//     process_viewer
// Verify against the committed stage fixture:
//     process_viewer --check ../fixtures/process-viewer-tour-stages.json
//
// Only public installed headers (AVUI::core) are used.
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <exception>
#include <fstream>
#include <iomanip>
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
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/table.hpp>

namespace {

using nlohmann::json;

constexpr const char* kAppId = "avui-reference-process-viewer";
const avui::Size kTooSmall{10, 3};
const avui::Size kFullSize{96, 24};

const char* const kNames[] = {
    "avui-runner", "python3",    "avui-worker",     "cmake",
    "nvim",        "avui-daemon", "dbus-daemon",    "systemd-journal",
};

// The deterministic process table snapshot for probe tick `tick`.
json snapshot(std::int64_t tick) {
    json rows = json::array();
    for (std::size_t index = 0; index < std::size(kNames); ++index) {
        const double cpu =
            static_cast<double>((index * 7 + static_cast<std::size_t>(tick) * 3) % 47) * 1.5;
        // Round to one decimal like the Python realization.
        std::ostringstream rounded;
        rounded << std::fixed << std::setprecision(1) << cpu;
        json row;
        row["pid"] = 1000 + index;
        row["name"] = kNames[index];
        row["cpu"] = std::stod(rounded.str());
        row["mem_mb"] =
            40 + static_cast<std::int64_t>((index * 13 + static_cast<std::size_t>(tick)) % 90);
        row["state"] = (index + static_cast<std::size_t>(tick)) % 5 == 0
                           ? "sleeping"
                           : "running";
        rows.push_back(std::move(row));
    }
    return rows;
}

struct Stage {
    std::string name;
    std::string provider;
    std::string presentation;
    std::size_t rows = 0;
    std::size_t visible = 0;
    std::string filter;
    std::string sort;
    std::vector<std::int64_t> selection;
    std::optional<std::int64_t> cursor;
};

class ProcessViewer {
  public:
    ProcessViewer() {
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

        build();
        wire_providers();
        root_ref_ = &tree_->mount_root(std::move(root_));
        pipeline_->set_layout_root(root_ref_, &layout_);
        app_.drain(4096);
        focus_.push_scope(avui::focus::ScopeConfig{"main", root_ref_},
                          "viewer mount");
    }

    std::vector<Stage> run_tour() {
        std::vector<Stage> stages;
        stages.push_back(stage("empty"));
        providers_.start("probe");
        stages.push_back(stage("loading"));
        advance(30);
        stages.push_back(stage("populated"));

        std::vector<avui::widgets::TableSortDescriptor> cpu_order;
        cpu_order.push_back({"cpu", avui::widgets::TableSortDirection::Desc});
        cpu_order.push_back({"pid", avui::widgets::TableSortDirection::Asc});
        if (!table_->set_sort(std::move(cpu_order))) {
            throw std::runtime_error("cpu sort rejected");
        }
        settle_sort();
        advance(5);
        stages.push_back(stage("sorted"));

        if (!table_->move_cursor_edge(true, false)) {
            throw std::runtime_error("cursor could not move to the top");
        }
        key("Space");
        key("Down");
        key("Space");
        advance(5);
        stages.push_back(stage("selected"));

        std::vector<avui::widgets::TableSortDescriptor> pid_order;
        pid_order.push_back({"pid", avui::widgets::TableSortDirection::Asc});
        if (!table_->set_sort(std::move(pid_order))) {
            throw std::runtime_error("pid sort rejected");
        }
        settle_sort();
        advance(5);
        stages.push_back(stage("re-sorted"));

        table_->set_filter("avui");
        advance(5);
        stages.push_back(stage("filtered"));
        table_->set_filter("");

        advance(230);
        stages.push_back(stage("updated"));
        advance(175);
        stages.push_back(stage("degraded-sample"));
        advance(200);
        stages.push_back(stage("probe-timeout"));
        advance(600);
        stages.push_back(stage("recovered"));
        advance(1000);
        stages.push_back(stage("stale"));

        providers_.stop("probe", "operator cancelled the slow probe");
        app_.drain(4096);
        stages.push_back(stage("cancelled"));

        backend_.resize(kTooSmall);
        app_.drain(4096);
        stages.push_back(stage("too-small"));
        backend_.resize(kFullSize);
        app_.drain(4096);
        advance(5);
        stages.push_back(stage("recovered-size"));
        return stages;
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

    nlohmann::ordered_json stages_json(const std::vector<Stage>& stages) const {
        // ordered_json keeps the documented key order so the stage fixture
        // is byte-identical to the Python realization's output.
        nlohmann::ordered_json out;
        out["application"] = kAppId;
        out["scenario"] = "tour";
        out["families"] = json::array({"AC-DATA", "AC-INPUT"});
        nlohmann::ordered_json items = nlohmann::ordered_json::array();
        for (const Stage& s : stages) {
            nlohmann::ordered_json item;
            item["name"] = s.name;
            item["provider"] = s.provider;
            item["presentation"] = s.presentation;
            item["rows"] = s.rows;
            item["visible"] = s.visible;
            item["filter"] = s.filter;
            item["sort"] = s.sort;
            json selection = json::array();
            for (const std::int64_t key : s.selection) {
                selection.push_back(key);
            }
            item["selection"] = std::move(selection);
            item["cursor"] = s.cursor.has_value() ? json(*s.cursor)
                                                  : json(nullptr);
            items.push_back(std::move(item));
        }
        out["stages"] = std::move(items);
        return out;
    }

  private:
    void build() {
        std::vector<avui::data::ColumnMeta> columns;
        columns.emplace_back("pid", "int", "auto", true, true, "PID");
        columns.emplace_back("name", "string", "auto", true, true, "Process");
        columns.emplace_back("cpu", "float", "auto", true, true, "CPU %");
        columns.emplace_back("mem_mb", "int", "auto", true, true, "Mem MiB");
        columns.emplace_back("state", "string", "auto", true, true, "State");
        auto model = std::make_unique<avui::data::TableModel>(
            "processes", "pid", std::move(columns), 64);
        model_ = model.get();
        models_.add(std::move(model));

        auto table = std::make_unique<avui::widgets::Table>(
            config_of("process-table"), *model_);
        std::vector<avui::widgets::TableColumnSpec> specs;
        specs.push_back({"pid", "PID", "int"});
        specs.push_back({"name", "Process", "string"});
        specs.push_back({"cpu", "CPU %", "float"});
        specs.push_back({"mem_mb", "Mem MiB", "int"});
        specs.push_back({"state", "State", "string"});
        table->set_columns(std::move(specs));
        table->set_selection_mode(avui::widgets::TableSelectionMode::MultiRow);
        table->set_filter_mode(avui::widgets::TableFilterMode::Substring);
        table_ = table.get();

        auto frame = std::make_unique<avui::widgets::Frame>(
            config_of("table-frame"));
        frame->set_title(
            "Processes - s sort / f filter / space select / c cancel probe");
        frame->set_padding(1);
        frame->add_child(std::move(table));

        auto title = std::make_unique<avui::widgets::Label>(config_of("title"));
        title->set_text(
            "AVUI process viewer - keyed table, stable selection, "
            "cancellable probes");
        title->set_align(avui::widgets::LabelAlign::Center);

        status_ = new avui::widgets::StatusBar(config_of("status"));
        status_->set_fields(json::array({
            json{{"id", "probe"}, {"text", "probe ..."}, {"width", "auto"}},
            json{{"id", "rows"}, {"text", "rows 0"}, {"width", "auto"}},
            json{{"id", "selection"}, {"text", "selected 0"}, {"width", "auto"}},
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
        root->add_child(std::move(frame));
        root->add_child(std::unique_ptr<avui::Widget>(status_));
        root_ = std::move(root);
    }

    void wire_providers() {
        // The process probe: a scripted slow source. Full snapshots arrive
        // as upserts (keys stable); a degraded partial sample and a probe
        // timeout exercise the failure presentations; a long Wait step
        // stands in for the slow probe that the tour cancels mid-flight.
        avui::data::ProviderConfig probe_config;
        probe_config.id = "probe";
        probe_config.stale_after_ms = 800;
        probe_config.retry.max = 2;
        probe_config.retry.base_ms = 150;
        std::vector<avui::data::TestStep> steps;
        avui::data::TestStep first;
        first.delay_ms = 5;
        first.value = json{{"rows", snapshot(0)}};
        steps.push_back(first);
        avui::data::TestStep second;
        second.delay_ms = 250;
        second.value = json{{"rows", snapshot(1)}};
        steps.push_back(second);
        avui::data::TestStep partial;
        partial.delay_ms = 200;
        partial.kind = avui::data::TestStep::Kind::EmitDegraded;
        partial.value = json{{"rows", snapshot(2)}};
        partial.malformed = 2;
        steps.push_back(partial);
        avui::data::TestStep timeout;
        timeout.delay_ms = 200;
        timeout.kind = avui::data::TestStep::Kind::Timeout;
        timeout.error = "probe exceeded its deadline";
        steps.push_back(timeout);
        avui::data::TestStep recovered;
        recovered.delay_ms = 300;
        recovered.value = json{{"rows", snapshot(3)}};
        steps.push_back(recovered);
        avui::data::TestStep slow;
        slow.delay_ms = 30000;
        slow.kind = avui::data::TestStep::Kind::Wait;
        steps.push_back(slow);
        providers_.add(std::make_unique<avui::data::TestProvider>(
            probe_config, std::move(steps)));

        transforms_->add(
            "probe_rows",
            [](const json& input, const json&) {
                if (!input.is_object() || !input.contains("rows")) {
                    return avui::data::TransformResult::failure(
                        "probe_rows expects a snapshot record with a rows "
                        "array");
                }
                return avui::data::TransformResult::success(
                    input.at("rows"));
            },
            "extract the process rows from a probe snapshot");
        avui::data::BindingDeclaration feed;
        feed.id = "process-feed";
        feed.source = "provider:probe";
        feed.target = "model:" + model_->id();
        feed.transform = {"probe_rows"};
        feed.merge = avui::data::MergePolicy::Upsert;
        engine_.add(std::move(feed));
    }

    bool render() {
        const auto frame = pipeline_->render_frame();
        return frame.has_value() && frame->commit_succeeded;
    }

    std::string provider_state() const {
        const avui::data::Provider* probe = providers_.lookup("probe");
        return probe == nullptr ? std::string("unknown")
                                : avui::data::to_string(probe->state());
    }

    void refresh_status() {
        std::string state = provider_state();
        std::transform(state.begin(), state.end(), state.begin(),
                       [](unsigned char c) {
                           return c == 'A' || c == 'B' || c == 'C' ||
                                          c == 'D' || c == 'E' || c == 'F' ||
                                          c == 'G' || c == 'H' || c == 'I' ||
                                          c == 'J' || c == 'K' || c == 'L' ||
                                          c == 'M' || c == 'N' || c == 'O' ||
                                          c == 'P' || c == 'Q' || c == 'R' ||
                                          c == 'S' || c == 'T' || c == 'U' ||
                                          c == 'V' || c == 'W' || c == 'X' ||
                                          c == 'Y' || c == 'Z'
                                      ? static_cast<char>(c - 'A' + 'a')
                                      : static_cast<char>(c);
                       });
        status_->set_field_text("probe", "probe " + state);
        status_->set_field_text(
            "rows", "rows " + std::to_string(table_->visible_row_count()) +
                        "/" + std::to_string(model_->row_count()));
        status_->set_field_text(
            "selection",
            "selected " + std::to_string(table_->row_selection().size()));
        status_->set_field_text("clock",
                                "t=" + std::to_string(clock_.now_ms()) + "ms");
    }

    void advance(std::int64_t milliseconds) {
        std::int64_t remaining = milliseconds;
        while (remaining > 0) {
            const std::int64_t step = std::min<std::int64_t>(remaining, 25);
            clock_.advance_ms(step);
            app_.drain(65536);
            remaining -= step;
        }
        render();
    }

    // Sorting runs off the writer on a bounded executor and completes
    // through the runtime queue; settle it deterministically before the
    // next observation so every stage sees the finished order.
    void settle_sort() {
        for (int attempt = 0; attempt < 2000; ++attempt) {
            app_.drain(65536);
            const auto counters = table_->sort_counters();
            if (counters.completed >= counters.submitted) {
                return;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        throw std::runtime_error("table sort did not settle");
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
        observed.provider = provider_state();
        observed.presentation = avui::to_string(table_->presentation_state());
        observed.rows = model_->row_count();
        observed.visible = table_->visible_row_count();
        observed.filter = table_->filter_property().get();
        std::string sorting;
        for (const auto& descriptor : table_->sorting()) {
            if (!sorting.empty()) {
                sorting += "+";
            }
            sorting += descriptor.column + ":" +
                       (descriptor.direction ==
                                avui::widgets::TableSortDirection::Desc
                            ? "desc"
                            : "asc");
        }
        observed.sort = std::move(sorting);
        for (const json& key : table_->row_selection().keys()) {
            observed.selection.push_back(key.get<std::int64_t>());
        }
        std::sort(observed.selection.begin(), observed.selection.end());
        const std::optional<json> cursor = table_->cursor_identity();
        if (cursor.has_value() && cursor->is_number()) {
            observed.cursor = cursor->get<std::int64_t>();
        }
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

    static avui::style::CompiledTheme make_theme() {
        avui::style::Theme theme;
        theme.name = "reference";
        theme.version = "1.0.0";
        avui::tags::TypeRegistry types;
        for (const char* type :
             {"View", "Dock", "Frame", "Label", "Table", "StatusBar"}) {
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
        avui::backend::HeadlessBackend::Config{kFullSize, "process-viewer"}};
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
    avui::widgets::Table* table_ = nullptr;
    avui::widgets::StatusBar* status_ = nullptr;
    avui::data::TableModel* model_ = nullptr;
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
            std::cerr << "usage: process_viewer [--format text|json] "
                         "[--check FIXTURE]\n";
            return 2;
        }
    }

    ProcessViewer viewer;
    std::vector<Stage> stages;
    try {
        stages = viewer.run_tour();
    } catch (...) {
        viewer.shutdown();
        throw;
    }
    const nlohmann::ordered_json report = viewer.stages_json(stages);
    viewer.shutdown();

    if (!check_path.empty()) {
        std::ifstream fixture_stream(check_path);
        if (!fixture_stream) {
            std::cerr << "process_viewer: cannot open fixture " << check_path
                      << "\n";
            return 2;
        }
        nlohmann::ordered_json fixture;
        try {
            fixture_stream >> fixture;
        } catch (const std::exception& error) {
            std::cerr << "process_viewer: fixture parse failed: "
                      << error.what() << "\n";
            return 2;
        }
        if (fixture != report) {
            std::cerr << "process_viewer: stage fixture mismatch\n"
                      << "--- expected:\n"
                      << fixture.dump(2) << "\n--- observed:\n"
                      << report.dump(2) << "\n";
            return 1;
        }
        std::cout << "process_viewer: stage fixture verified ("
                  << stages.size() << " stages)\n";
        return 0;
    }

    if (json_output) {
        std::cout << report.dump(2) << '\n';
    } else {
        for (const Stage& s : stages) {
            std::cout << "--- stage: " << s.name
                      << " (provider=" << s.provider
                      << " presentation=" << s.presentation
                      << " rows=" << s.rows << " visible=" << s.visible
                      << ")\n";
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
        std::cerr << "process_viewer: " << error.what() << "\n";
        return 1;
    } catch (const std::exception& error) {
        std::cerr << "process_viewer: unexpected failure: " << error.what()
                  << "\n";
        return 1;
    }
}
