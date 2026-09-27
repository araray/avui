// Declarative dashboard — AVUI reference application (C++ harness).
//
// Table 16.14 row "Declarative dashboard": the avui.app/v1 document
// `dashboard.yaml` runs end to end with zero application code under both
// runners (`avui-run run` here, `avui run` in Python). This harness adds
// the one piece the interactive runners cannot provide headlessly: a
// fully deterministic scripted tour of the SAME document through the
// public library host (DeclarativeRuntimeHost) on a VirtualClock, ending
// in an avui.record/v1 recording fixture.
//
// Scenario families (declared for AVUI-DOC-013):
//   AC-CONFIG — zero-code document, profile/trust gates (AC-08 shapes)
//
// The tour advances virtual time across the document's scripted health
// probe (good -> degraded -> error -> recovered), lets the static and
// file providers deliver, and records every committed frame plus the
// semantic tree. Output: a stage summary (JSON on stdout with --format
// json) and, with --record PATH, the recording fixture.
//
// Run (headless, deterministic):
//     record_tour ../dashboard.yaml
// Record the fixture:
//     record_tour ../dashboard.yaml --record ../recording/dashboard-tour.json
// Verify against the committed stage fixture:
//     record_tour ../dashboard.yaml --check ../fixtures/declarative-tour-stages.json
//
// Only public installed headers (AVUI::core + AVUI::config) are used.
#include <algorithm>
#include <chrono>
#include <thread>
#include <cstdint>
#include <exception>
#include <fstream>
#include <iostream>
#include <memory>
#include <sstream>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/headless.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/source.hpp>
#include <avui/config/validation.hpp>
#include <avui/persistence/recording.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/semantic_tree.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/table.hpp>

namespace {

using nlohmann::json;

const avui::Size kFullSize{96, 24};

std::string read_file(const std::string& path) {
    std::ifstream stream(path, std::ios::binary);
    if (!stream) {
        throw std::runtime_error("cannot open " + path);
    }
    std::ostringstream buffer;
    buffer << stream.rdbuf();
    return buffer.str();
}

struct Stage {
    std::string name;
    std::string subtitle;
    std::string health;
    std::size_t repairs = 0;
    std::string score_state;
};

int run(int argc, char** argv) {
    std::string config_path;
    std::string record_path;
    std::string check_path;
    bool json_output = false;
    for (int i = 1; i < argc; ++i) {
        const std::string_view arg = argv[i];
        if (arg == "--record" && i + 1 < argc) {
            record_path = argv[++i];
        } else if (arg == "--check" && i + 1 < argc) {
            check_path = argv[++i];
        } else if (arg == "--format" && i + 1 < argc) {
            json_output = std::string_view(argv[++i]) == "json";
        } else if (config_path.empty()) {
            config_path = argv[i];
        } else {
            std::cerr << "usage: record_tour CONFIG [--record PATH] "
                         "[--check FIXTURE] [--format text|json]\n";
            return 2;
        }
    }
    if (config_path.empty()) {
        std::cerr << "usage: record_tour CONFIG [--record PATH] "
                     "[--check FIXTURE] [--format text|json]\n";
        return 2;
    }

    // The document's file provider uses a path relative to the document
    // itself; run from the document's directory regardless of where the
    // harness was invoked from.
    const std::filesystem::path config_fs(config_path);
    if (config_fs.has_parent_path()) {
        std::error_code ignored;
        std::filesystem::current_path(config_fs.parent_path(), ignored);
    }
    const std::string source_text = read_file(config_path);
    avui::config::SourceResult parsed = avui::config::parse_app_source(
        source_text, config_path);
    if (!parsed.document.has_value()) {
        std::cerr << "record_tour: source parsing failed\n";
        return 1;
    }
    avui::config::ConstructionResult built =
        avui::config::build_app_construction_plan(std::move(*parsed.document));
    if (!built.ok() || !built.plan.has_value()) {
        std::cerr << "record_tour: construction planning failed\n";
        return 1;
    }

    avui::VirtualClock clock;
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{kFullSize, "declarative"}};
    (void)backend.initialize();
    std::vector<Stage> stages;
    bool tour_ok = true;
    std::optional<std::string> failure;
    std::unique_ptr<avui::persistence::ApplicationRecorder> recorder;
    {
    avui::config::DeclarativeRuntimeHost host(std::move(*built.plan), backend,
                                              clock);
    avui::render::FramePipeline& pipeline = host.pipeline();
    avui::Application& app = host.application();

    if (!record_path.empty()) {
        avui::persistence::RecordingOptions options;
        options.application_id = "com.example.avui-reference-dashboard";
        options.application_version = "1";
        options.configuration = json{{"scenario", "tour"}};
        recorder =
            std::make_unique<avui::persistence::ApplicationRecorder>(
                std::move(options));
    }

    host.start();
    (void)host.run_cycle();

    auto advance = [&](std::int64_t milliseconds) {
        std::int64_t remaining = milliseconds;
        while (remaining > 0) {
            const std::int64_t step = std::min<std::int64_t>(remaining, 25);
            clock.advance_ms(step);
            app.drain(65536);
            remaining -= step;
        }
        (void)host.run_cycle();
    };

    auto observe = [&](const char* name) {
        // Force a deterministic full-repair frame so every observed stage
        // commits exactly once, then read the bound widget state directly.
        pipeline.request_full_repair();
        (void)host.run_cycle();
        Stage stage;
        stage.name = name;
        stage.subtitle = "...";
        stage.health = "...";
        const avui::Widget* subtitle = host.tree().find("subtitle");
        if (subtitle != nullptr) {
            stage.subtitle =
                const_cast<avui::widgets::Label*>(
                    dynamic_cast<const avui::widgets::Label*>(subtitle))
                    ->text_property().get();
        }
        const avui::Widget* health = host.tree().find("health-state");
        if (health != nullptr) {
            stage.health =
                const_cast<avui::widgets::Label*>(
                    dynamic_cast<const avui::widgets::Label*>(health))
                    ->text_property().get();
        }
        const avui::Widget* repairs = host.tree().find("repair-table");
        if (repairs != nullptr) {
            stage.repairs =
                dynamic_cast<const avui::widgets::Table*>(repairs)
                    ->model().row_count();
        }
        const avui::Widget* bar = host.tree().find("health-bar");
        const auto* gauge =
            dynamic_cast<const avui::DataWidget*>(bar);
        if (gauge != nullptr) {
            stage.score_state = avui::to_string(gauge->presentation_state());
        }
        stages.push_back(std::move(stage));
    };

    // The document's own scripted health provider walks good (t=5) ->
    // degraded (t=205) -> error (t=355) -> recovered (t=605); the static
    // providers deliver on start and the file provider's one-shot read
    // completes on its bounded worker, so settle that delivery (a real,
    // bounded wait) before pinning the tour to virtual time.
    for (int attempt = 0; attempt < 2000; ++attempt) {
        app.drain(65536);
        (void)host.run_cycle();
        const avui::Widget* repairs = host.tree().find("repair-table");
        const auto* table =
            dynamic_cast<const avui::widgets::Table*>(repairs);
        if (table != nullptr && table->model().row_count() == 8) {
            break;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    // Recording starts only after the settle: every captured frame then
    // lands at a deterministic virtual time (full-repair frames per stage
    // plus the rate-capped autonomous frames of the scripted advances).
    if (recorder != nullptr) {
        pipeline.set_frame_observer([&](const avui::DisplayList& frame) {
            const std::uint64_t tick_ms =
                static_cast<std::uint64_t>(clock.now_ms());
            recorder->capture_capabilities(frame.seq,
                                           backend.capabilities());
            if (recorder->capture_frame(tick_ms, frame)) {
                recorder->capture_semantic(
                    frame.seq, tick_ms,
                    avui::SemanticTree(host.tree()).snapshot());
            }
        });
    }
    advance(10);
    observe("settled");
    advance(200);
    observe("degraded");
    advance(150);
    observe("error");
    advance(250);
    observe("recovered");
    // No further samples: the declared stale windows cross while the
    // final wait step is pending.
    advance(895);
    observe("stale");

    const bool shutdown_ok =
        host.request_shutdown("tour complete") != avui::PostResult::Rejected;
    if (shutdown_ok) {
        (void)host.run_cycle();
    } else {
        failure = "shutdown request was rejected";
    }
    } // host scope: the declarative runtime tears down deterministically

    nlohmann::ordered_json report;
    report["application"] = "com.example.avui-reference-dashboard";
    report["scenario"] = "tour";
    report["families"] = json::array({"AC-CONFIG"});
    nlohmann::ordered_json items = nlohmann::ordered_json::array();
    for (const Stage& s : stages) {
        nlohmann::ordered_json item;
        item["name"] = s.name;
        item["subtitle"] = s.subtitle;
        item["health"] = s.health;
        item["repairs"] = s.repairs;
        item["score"] = s.score_state;
        items.push_back(std::move(item));
    }
    report["stages"] = std::move(items);
    if (recorder != nullptr) {
        report["recorded_frames"] = recorder->frames();
        report["recorded_semantic"] = recorder->semantic_count();
        const avui::persistence::RecordingMetadata metadata =
            recorder->finalize(record_path);
        (void)metadata;
    }

    if (failure.has_value()) {
        std::cerr << "record_tour: " << *failure << "\n";
        return 1;
    }

    if (!check_path.empty()) {
        std::ifstream fixture_stream(check_path);
        if (!fixture_stream) {
            std::cerr << "record_tour: cannot open fixture " << check_path
                      << "\n";
            return 2;
        }
        nlohmann::ordered_json fixture;
        try {
            fixture_stream >> fixture;
        } catch (const std::exception& error) {
            std::cerr << "record_tour: fixture parse failed: " << error.what()
                      << "\n";
            return 2;
        }
        if (fixture != report) {
            std::cerr << "record_tour: stage fixture mismatch\n"
                      << "--- expected:\n"
                      << fixture.dump(2) << "\n--- observed:\n"
                      << report.dump(2) << "\n";
            return 1;
        }
        std::cout << "record_tour: stage fixture verified ("
                  << stages.size() << " stages)\n";
        return 0;
    }

    if (json_output) {
        std::cout << report.dump(2) << '\n';
    } else {
        for (const Stage& s : stages) {
            std::cout << "--- stage: " << s.name << "\n";
        }
        std::cout << "declarative tour complete\n";
    }
    return 0;
}

} // namespace

int main(int argc, char** argv) {
    try {
        return run(argc, argv);
    } catch (const std::exception& error) {
        std::cerr << "record_tour: " << error.what() << "\n";
        return 1;
    }
}
