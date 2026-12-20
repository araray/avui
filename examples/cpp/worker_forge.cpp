// worker_forge — the C++ twin of examples/python/worker_forge.py: the same
// six-job scoped worker forge rendered twice (dispatch, then settled) on one
// virtual clock, compared byte-for-byte against the golden fixture the
// Python twin captured. The Python side drives spawn-isolated CPU child
// processes; the public C++ seam runs the same payload on the
// in-process WidgetWorkerFacility with a controlled dispatch queue. On
// success the fixture bytes are printed to stdout; on mismatch a diff
// summary goes to stderr and the exit code is nonzero.
#include <algorithm>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <fstream>
#include <future>
#include <iostream>
#include <iterator>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/data/models.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/engine.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/runtime/widget_worker.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/table.hpp>

namespace {

using avui::VirtualClock;
using avui::Widget;
using avui::WidgetConfig;
using avui::WidgetTree;
using avui::data::ColumnMeta;
using avui::data::MergePolicy;
using avui::data::TableModel;
using avui::EventEmitter;
using avui::PresentationState;
using avui::events::Router;
using avui::layout::Axis;
using avui::layout::DockEdge;
using avui::layout::LayoutEngine;
using avui::layout::Length;
using avui::widgets::Dock;
using avui::widgets::Frame;
using avui::widgets::Label;
using avui::widgets::LabelAlign;
using avui::widgets::ProgressBar;
using avui::widgets::SplitPane;
using avui::widgets::Stack;
using avui::widgets::StatusBar;
using avui::widgets::Table;

const std::string kHeader = "AVUI worker forge — six scoped CPU jobs";
const std::string kAddressPrefix =
    "avui://app/avui-worker-forge/view/main/widget/";
const std::int64_t kEchoDeadlineMs = 50;
const std::int64_t kClockAdvanceMs = 350;
constexpr std::size_t kDeltaIndex = 3;
constexpr std::size_t kEchoIndex = 4;
constexpr int kWaitSpinBound = 10000;

// (job, kind, grid edge, grind iterations, dispatch progress of 16)
struct ForgeJob {
    std::string job;
    std::string kind;
    std::int64_t edge;
    std::int64_t grind;
    std::int64_t progress;
    bool has_deadline;
};

const std::vector<ForgeJob> kJobs = {
    {"alpha", "cast", 64, 1'500'000, 5, false},
    {"bravo", "cast", 48, 1'500'000, 8, false},
    {"charlie", "cast", 32, 1'500'000, 3, false},
    {"delta", "cast", 96, 8'000'000, 11, false},
    {"echo", "smelt", 40, 8'000'000, 2, true},
    {"foxtrot", "cast", 72, 1'500'000, 6, false},
};

// The same pure int64 grind the Python payload runs in its child processes.
nlohmann::json forge_payload(const nlohmann::json& input) {
    const std::string job = input.at("job").get<std::string>();
    const std::int64_t edge = input.at("edge").get<std::int64_t>();
    const std::int64_t grind = input.at("grind").get<std::int64_t>();
    std::int64_t tally = 0;
    for (std::int64_t index = 0; index < grind; ++index) {
        tally = (tally * 31 + 7) % 1000003;
    }
    std::int64_t digest = 0;
    for (std::int64_t y = 0; y < edge; ++y) {
        for (std::int64_t x = 0; x < edge; ++x) {
            digest = (digest + (x * 131 + y * 137) % 251) % 65536;
        }
    }
    return nlohmann::json{
        {"job", job},
        {"cells", edge * edge},
        {"digest", digest},
        {"tally", tally},
    };
}

WidgetConfig widget_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    return config;
}

std::unique_ptr<Frame> framed(std::string id, std::string title,
                             std::unique_ptr<Widget> child,
                             std::string footer = {}) {
    auto frame = std::make_unique<Frame>(widget_config(std::move(id)));
    frame->set_title(std::move(title));
    if (!footer.empty()) {
        frame->set_footer(std::move(footer));
    }
    frame->set_padding(1);
    frame->add_child(std::move(child));
    return frame;
}

struct Scene {
    std::unique_ptr<Widget> root;
    std::map<std::string, ProgressBar*> bars; // keyed by job name
    std::shared_ptr<TableModel> model;        // the Table references it
    StatusBar* status = nullptr;
};

Scene compose_scene() {
    auto root = std::make_unique<Dock>(widget_config("root"));
    auto title = std::make_unique<Label>(widget_config("title"));
    title->set_text(kHeader);
    title->set_align(LabelAlign::Center);

    // --- job table (keyed model, fixed-width columns) ----------------------
    auto model = std::make_shared<TableModel>(
        "forge-jobs", "job",
        std::vector<ColumnMeta>{
            {"job", "string", "fixed(8)", true, true},
            {"kind", "string", "fixed(8)", false, true},
            {"cells", "int", "fixed(8)", false, true},
            {"state", "string", "fixed(16)", false, true},
        });
    nlohmann::json batch = nlohmann::json::array();
    for (const ForgeJob& job : kJobs) {
        batch.push_back(nlohmann::json{
            {"job", job.job},
            {"kind", job.kind},
            {"cells", job.edge * job.edge},
            {"state", "running"},
        });
    }
    model->apply_merge(batch, MergePolicy::Replace);
    auto jobs_table =
        std::make_unique<Table>(widget_config("jobs-table"), *model);
    auto jobs_frame = framed(
        "jobs", "Forge jobs — keyed table model", std::move(jobs_table),
        std::to_string(kJobs.size()) +
            " rows · identity stable across merges");

    // --- worker lanes (one ProgressBar per job) ---------------------------
    auto lanes =
        std::make_unique<Stack>(widget_config("lanes-stack"), Axis::Vertical);
    lanes->set_tracks(
        std::vector<Length>(kJobs.size(), Length::cells(2)));
    std::map<std::string, ProgressBar*> bars;
    for (const ForgeJob& job : kJobs) {
        auto bar =
            std::make_unique<ProgressBar>(widget_config("lane-" + job.job));
        bar->set_range(0, 16);
        bar->set_value(0);
        bar->set_label(job.job);
        bars[job.job] = bar.get();
        lanes->add_child(std::move(bar));
    }
    auto lanes_frame = framed(
        "lanes", "Worker lanes — progress per job", std::move(lanes),
        "parent-side scalar progress · RUN-051");

    auto workspace = std::make_unique<SplitPane>(widget_config("workspace"),
                                                 Axis::Vertical);
    workspace->set_weights({16, 11});
    workspace->add_child(std::move(lanes_frame));
    workspace->add_child(std::move(jobs_frame));

    auto status = std::make_unique<StatusBar>(widget_config("status"));
    status->set_fields(nlohmann::json::array({
        nlohmann::json{{"id", "view"},
                        {"text", "worker forge"},
                        {"width", "auto"}},
        nlohmann::json{{"id", "phase"},
                        {"text", "dispatching six jobs"},
                        {"width", "flex"},
                        {"state", "loading"}},
        nlohmann::json{{"id", "count"},
                        {"text", std::to_string(kJobs.size()) + " jobs"},
                        {"width", "auto"},
                        {"align", "right"}},
    }));
    status->set_animated_loading(true);
    status->set_spinner("dots");
    StatusBar* status_ptr = status.get();

    root->set_edges({DockEdge::Top, DockEdge::Fill, DockEdge::Bottom});
    root->set_extents(
        {Length::cells(1), Length::fill(), Length::cells(1)});
    root->add_child(std::move(title));
    root->add_child(std::move(workspace));
    root->add_child(std::move(status));

    Scene scene;
    scene.root = std::move(root);
    scene.bars = std::move(bars);
    scene.model = std::move(model);
    scene.status = status_ptr;
    return scene;
}

std::optional<std::string> read_fixture() {
    const std::string path =
        std::string(AVUI_EXAMPLES_FIXTURES_DIR) +
        "/worker-forge-frame.txt";
    std::ifstream file(path, std::ios::binary);
    if (!file) {
        return std::nullopt;
    }
    std::string data{std::istreambuf_iterator<char>(file),
                    std::istreambuf_iterator<char>()};
    if (data.empty()) {
        return std::nullopt;
    }
    return data;
}

std::vector<std::string_view> split_lines(std::string_view text) {
    std::vector<std::string_view> lines;
    std::size_t start = 0;
    while (true) {
        const std::size_t newline = text.find('\n', start);
        if (newline == std::string_view::npos) {
            lines.push_back(text.substr(start));
            return lines;
        }
        lines.push_back(text.substr(start, newline - start));
        start = newline + 1;
    }
}

int report_mismatch(const std::string& actual, const std::string& fixture) {
    const std::vector<std::string_view> actual_lines = split_lines(actual);
    const std::vector<std::string_view> fixture_lines =
        split_lines(fixture);
    std::cerr << "worker forge output differs from fixture: "
              << actual_lines.size() << " lines rendered, "
              << fixture_lines.size() << " expected";
    const std::size_t common =
        std::min(actual_lines.size(), fixture_lines.size());
    std::size_t reported = 0;
    for (std::size_t index = 0; index < common && reported < 5; ++index) {
        if (actual_lines[index] != fixture_lines[index]) {
            if (reported == 0) {
                std::cerr << "; first differing lines:";
            }
            std::cerr << " " << (index + 1);
            ++reported;
        }
    }
    if (reported == 0) {
        std::cerr << "; common prefix identical";
    }
    std::cerr << "\n";
    return 1;
}

// Parent-side bookkeeping for one submitted forge job. The completion
// callback only ever runs on queue drains inside render_forge, after the
// calls vector is fully built, so capturing it by reference is safe.
struct ForgeCall {
    std::uint64_t task_id = 0;
    std::string job;
    std::int64_t cells = 0;
    std::int64_t digest = 0;
    bool ok = false;
    bool deadline_failed = false;
    bool completion_seen = false;
};

std::string render_forge() {
    VirtualClock clock;
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{{120, 30}}};
    backend.initialize();
    avui::Application app{"avui-worker-forge", clock};
    avui::render::FramePipeline pipeline{backend, clock};
    LayoutEngine layout{LayoutEngine::Config{4, std::nullopt}};
    avui::tags::TagIndex tag_index;
    EventEmitter emitter{[&] { return app.next_sequence(); }, clock,
                     "avui-worker-forge"};
    avui::commands::CommandRegistry commands{emitter};
    avui::focus::FocusManager focus{emitter};
    Router router{emitter, commands};

    WidgetTree::Config config;
    config.queue = &app.queue();
    config.tag_index = &tag_index;
    config.focus = &focus;
    config.pipeline = &pipeline;
    config.scheduler = &app.scheduler();
    config.router = &router;
    config.emitter = &emitter;
    config.parent_scope = &app.root_scope();
    config.address_prefix = kAddressPrefix;
    WidgetTree tree{std::move(config)};
    pipeline.set_sequence_source([&] { return app.next_sequence(); });
    router.set_focus_manager(&focus);

    Scene scene = compose_scene();
    Widget& root_ref = tree.mount_root(std::move(scene.root));
    pipeline.set_layout_root(&root_ref, &layout);
    app.drain(4096);

    // Hold the two executor lanes until the writer has captured dispatch,
    // cancelled delta and delivered echo's virtual deadline. A fast CPU or
    // a slow first paint must not decide which jobs beat the clock.
    auto executor = std::make_shared<avui::ThreadExecutor>(2);
    std::promise<void> dispatch;
    const auto ready = dispatch.get_future().share();
    for (int lane = 0; lane < 2; ++lane) {
        if (!executor->try_submit([ready] { ready.wait(); })) {
            throw std::runtime_error("forge dispatch gate was refused");
        }
    }
    // Destroy the facility before callback state, then the promise before
    // the executor. A broken promise also releases the lanes on error.
    std::vector<ForgeCall> calls;
    calls.reserve(kJobs.size());
    avui::WidgetWorkerFacility facility(app.queue(), app.scheduler(), executor);
    const avui::WidgetWorkerRegistrationResult registered =
        facility.registry().add<&forge_payload>(
            "worker_forge.forge_payload", "origin");
    if (!registered.ok) {
        throw std::runtime_error(
            "forge payload registration failed: " + registered.diagnostic);
    }
    facility.add_progress_observer(
        [&scene](const avui::WorkerProgressRecord& record) {
            const auto bar = scene.bars.find(record.name);
            if (bar != scene.bars.end()) {
                bar->second->set_value(
                    static_cast<double>(record.completed));
            }
        });

    for (std::size_t index = 0; index < kJobs.size(); ++index) {
        const ForgeJob& job = kJobs[index];
        ForgeCall call;
        call.job = job.job;
        call.cells = job.edge * job.edge;
        calls.push_back(std::move(call));
        avui::WidgetWorkerSubmission submission = facility.submit(
            "worker_forge.forge_payload",
            nlohmann::json{
                {"job", job.job},
                {"edge", job.edge},
                {"grind", job.grind},
            },
            [&calls, index](const avui::WidgetWorkerCompletion& completion) {
                ForgeCall& slot = calls[index];
                slot.completion_seen = true;
                if (completion.ok) {
                    slot.ok = true;
                    slot.cells =
                        completion.result.at("cells").get<std::int64_t>();
                    slot.digest =
                        completion.result.at("digest").get<std::int64_t>();
                } else if (completion.error ==
                           avui::WidgetWorkerErrorCode::DeadlineExceeded) {
                    slot.deadline_failed = true;
                }
            },
            nullptr, "forge", false, job.job,
            job.has_deadline
                ? std::optional<std::int64_t>(kEchoDeadlineMs)
                : std::nullopt,
            nullptr);
        if (!submission.accepted) {
            throw std::runtime_error("forge submit for " + job.job +
                                    " was refused: " + submission.diagnostic);
        }
        calls[index].task_id = submission.task_id;
    }
    for (std::size_t index = 0; index < kJobs.size(); ++index) {
        if (!facility.report_progress(calls[index].task_id,
                                     kJobs[index].progress, 16)) {
            throw std::runtime_error("forge progress report for " +
                                    kJobs[index].job + " was refused");
        }
    }
    app.drain(4096);

    // Captured at virtual t=0: every lane fed, every row still "running",
    // spinner on its first frame, delta not yet cancelled.
    const std::optional<avui::render::FrameMetrics> dispatch_metrics =
        pipeline.render_frame();
    if (!dispatch_metrics.has_value() || !dispatch_metrics->commit_succeeded) {
        throw std::runtime_error("forge dispatch frame did not commit");
    }
    const std::string dispatch_text = backend.plain_text();

    // delta's cooperative cancel lands synchronously: its callback is gone,
    // so no completion will ever arrive for it.
    if (!facility.cancel(calls[kDeltaIndex].task_id)) {
        throw std::runtime_error("forge cancel for delta was refused");
    }
    const auto delta_snapshot = facility.snapshot(calls[kDeltaIndex].task_id);
    if (!delta_snapshot.has_value() ||
        delta_snapshot->state != avui::WorkerState::Cancelled) {
        throw std::runtime_error("forge cancel for delta did not land");
    }

    // Expire echo while it is pending, then let the remaining jobs run.
    // The three intervening spinner ticks are not captured by a frame.
    clock.advance_ms(kClockAdvanceMs);
    app.drain(4096);
    dispatch.set_value();

    const auto collected = [&calls]() {
        std::size_t ok_seen = 0;
        bool echo_deadline = false;
        for (const ForgeCall& call : calls) {
            if (call.ok) {
                ++ok_seen;
            }
            if (call.deadline_failed) {
                echo_deadline = true;
            }
        }
        return ok_seen == 4 && echo_deadline;
    };
    bool settled = false;
    for (int spin = 0; spin < kWaitSpinBound && !settled; ++spin) {
        app.drain(256);
        settled = collected();
        if (!settled) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
    }
    if (!settled) {
        throw std::runtime_error(
            "forge jobs did not settle within the bounded wait");
    }
    if (calls[kDeltaIndex].completion_seen) {
        throw std::runtime_error(
            "cancelled forge job delta delivered a late completion");
    }

    // --- settle: final states, full bars, plain phase field -----------------
    std::size_t ok_count = 0;
    std::size_t deadline_count = 0;
    std::size_t cancelled_count = 0;
    std::vector<std::string> lines;
    std::map<std::string, std::string> final_states;
    nlohmann::json settled_batch = nlohmann::json::array();
    for (std::size_t index = 0; index < kJobs.size(); ++index) {
        const ForgeJob& job = kJobs[index];
        const ForgeCall& call = calls[index];
        std::string state;
        if (call.ok) {
            state = "ok";
            ++ok_count;
            scene.bars[job.job]->set_value(16);
            lines.push_back("job ok name=" + call.job +
                           " cells=" + std::to_string(call.cells) +
                           " digest=" + std::to_string(call.digest));
        } else if (call.deadline_failed) {
            state = "deadline-failed";
            ++deadline_count;
            lines.push_back("job deadline-failed name=" + call.job +
                            " cells=" + std::to_string(job.edge * job.edge));
        } else if (!call.completion_seen) {
            state = "cancelled";
            ++cancelled_count;
            lines.push_back("job cancelled name=" + call.job +
                            " cells=" + std::to_string(job.edge * job.edge));
        } else {
            throw std::runtime_error(
                "forge job " + call.job + " failed unexpectedly");
        }
        final_states[job.job] = state;
        settled_batch.push_back(nlohmann::json{
            {"job", job.job},
            {"kind", job.kind},
            {"cells", job.edge * job.edge},
            {"state", state},
        });
    }
    scene.model->apply_merge(settled_batch, MergePolicy::Replace);
    const std::string tally = std::to_string(ok_count) + " ok · " +
                              std::to_string(deadline_count) +
                              " deadline-failed · " +
                              std::to_string(cancelled_count) + " cancelled";
    scene.status->set_field_presentation("phase", PresentationState::Normal);
    scene.status->set_field_text("phase", "forge settled");
    scene.status->set_field_text("count", tally);

    app.drain(4096);
    const std::optional<avui::render::FrameMetrics> settled_metrics =
        pipeline.render_frame();
    if (!settled_metrics.has_value() || !settled_metrics->commit_succeeded) {
        throw std::runtime_error("forge settled frame did not commit");
    }
    const std::string settled_text = backend.plain_text();

    facility.close();
    app.run_shutdown("worker forge example complete");
    backend.shutdown();

    const std::string summary = "forge summary: " + tally;
    std::string out = kHeader + "\n\n";
    out += "=== forge: dispatch ===\n";
    out += dispatch_text;
    out += "\n\n=== forge: settled ===\n";
    out += settled_text;
    out += "\n\n";
    for (const std::string& line : lines) {
        out += line;
        out += '\n';
    }
    out += summary;
    out += '\n';
    return out;
}

} // namespace

int main() {
    std::string actual;
    try {
        actual = render_forge();
    } catch (const std::exception& error) {
        std::cerr << "worker forge failed: " << error.what() << "\n";
        return 1;
    }
    const std::optional<std::string> fixture = read_fixture();
    if (!fixture.has_value()) {
        std::cerr << "worker forge fixture is missing or empty under "
                  << AVUI_EXAMPLES_FIXTURES_DIR << "\n";
        return 1;
    }
    if (actual == *fixture) {
        std::cout.write(fixture->data(),
                        static_cast<std::streamsize>(fixture->size()));
        std::cout.flush();
        return 0;
    }
    return report_mismatch(actual, *fixture);
}
