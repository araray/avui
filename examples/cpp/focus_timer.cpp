// focus_timer — the C++ twin of examples/python/focus_timer.py: a
// pomodoro work/break queue driven by one-second scheduler ticks on the
// virtual clock. The tick derives the countdown, the elapsed ProgressBar,
// the caption, and the keyed table statuses from the clock alone; crossing
// the 25:00 deadline completes the session for real — the queue row
// flips to done, the next row flips to running, a modal Dialog opens with
// DialogAction buttons, three NotificationCenter cards stack over it — and
// an atomic ViewRegistry switch then reveals the stats view. The output
// is compared byte-for-byte against the golden fixture the Python twin
// captured; on success the fixture bytes are printed to stdout, on
// mismatch a diff summary goes to stderr and the exit code is nonzero.
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <iterator>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/data/models.hpp>
#include <avui/data/transforms.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/engine.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/style/engine.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/table.hpp>

namespace {

using avui::Attr;
using avui::Attrs;
using avui::Style;
using avui::VirtualClock;
using avui::Widget;
using avui::WidgetConfig;
using avui::WidgetTree;
using avui::data::ColumnMeta;
using avui::data::MergePolicy;
using avui::data::TableModel;
using avui::data::TransformRegistry;
using avui::EventEmitter;
using avui::events::Router;
using avui::layout::Axis;
using avui::layout::DockEdge;
using avui::layout::LayoutEngine;
using avui::layout::Length;
using avui::widgets::Dialog;
using avui::widgets::Dock;
using avui::widgets::Frame;
using avui::widgets::Label;
using avui::widgets::LabelAlign;
using avui::widgets::NotificationCenter;
using avui::widgets::NotificationRequest;
using avui::widgets::NotificationSeverity;
using avui::widgets::ProgressBar;
using avui::widgets::SplitPane;
using avui::widgets::Stack;
using avui::widgets::StatusBar;
using avui::widgets::Table;

const std::string kAppId = "avui-focus-timer";
const std::string kHeader =
    "AVUI focus timer — a pomodoro queue on the virtual clock";
const std::string kTitleText = "AVUI focus timer — pomodoro queue";
const std::string kTimerPrefix =
    "avui://app/avui-focus-timer/view/timer/widget/";
const std::string kStatsPrefix =
    "avui://app/avui-focus-timer/view/stats/widget/";
const std::int64_t kRunningAtMs = 15LL * 60 * 1000;
const std::int64_t kCompletionAtMs = 25LL * 60 * 1000 + 1000;
const std::int64_t kGoalFocusMinutes = 100;
const std::string kKeysHint =
    "Space pause · Ctrl-N next · S stats · Ctrl-X quit";

struct Session {
    std::string kind;
    std::int64_t seconds;
};

const std::vector<Session> kQueue = {
    {"work", 1500}, {"break", 300}, {"work", 1500}, {"break", 300},
};

std::string mmss(std::int64_t seconds) {
    const std::string minutes = std::to_string(seconds / 60);
    const std::string rest = std::to_string(seconds % 60);
    return (minutes.size() < 2 ? "0" + minutes : minutes) + ":" +
           (rest.size() < 2 ? "0" + rest : rest);
}

WidgetConfig widget_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    return config;
}

nlohmann::json queue_rows(std::size_t active_index) {
    nlohmann::json batch = nlohmann::json::array();
    for (std::size_t position = 0; position < kQueue.size(); ++position) {
        const std::string status = position < active_index ? "done"
            : position == active_index ? "running"
                                      : "pending";
        batch.push_back(nlohmann::json{
            {"session", std::int64_t(position + 1)},
            {"kind", kQueue[position].kind},
            {"length", mmss(kQueue[position].seconds)},
            {"status", status},
        });
    }
    return batch;
}

struct Scene {
    std::unique_ptr<Widget> timer_root;
    std::unique_ptr<Widget> stats_root;
    Label* countdown = nullptr;
    ProgressBar* progress = nullptr;
    Label* caption = nullptr;
    StatusBar* status = nullptr;
    std::shared_ptr<TableModel> sessions; // the Table references it
    Dialog* dialog = nullptr;
    NotificationCenter* center = nullptr;
    Label* stats_completed = nullptr;
    Label* stats_focus = nullptr;
    Label* stats_break = nullptr;
    Label* stats_next = nullptr;
    ProgressBar* goal = nullptr;
    StatusBar* stats_status = nullptr;
};

Scene compose_scene() {
    Scene scene;

    // --- timer view --------------------------------------------------------
    auto countdown = std::make_unique<Label>(widget_config("countdown"));
    countdown->set_align(LabelAlign::Center);
    Style bold;
    bold.attrs = Attrs{} | Attr::Bold;
    countdown->set_instance_style(bold);
    scene.countdown = countdown.get();

    auto progress = std::make_unique<ProgressBar>(widget_config("progress"));
    progress->set_label("elapsed");
    progress->set_formatter("format_time");
    scene.progress = progress.get();

    auto caption = std::make_unique<Label>(widget_config("caption"));
    caption->set_align(LabelAlign::Center);
    scene.caption = caption.get();

    auto block = std::make_unique<Stack>(widget_config("countdown-block"),
                                        Axis::Vertical);
    block->set_tracks(
        {Length::cells(1), Length::cells(1), Length::cells(1)});
    block->add_child(std::move(countdown));
    block->add_child(std::move(progress));
    block->add_child(std::move(caption));

    auto body = std::make_unique<Stack>(widget_config("timer-body"),
                                       Axis::Vertical);
    body->set_tracks(
        {Length::fill(), Length::cells(3), Length::fill()});
    body->add_child(
        std::make_unique<Label>(widget_config("timer-headspace")));
    body->add_child(std::move(block));
    body->add_child(
        std::make_unique<Label>(widget_config("timer-tailspace")));

    auto timer_frame = std::make_unique<Frame>(widget_config("timer-frame"));
    timer_frame->set_title("Focus — pomodoro countdown");
    timer_frame->set_padding(1);
    timer_frame->add_child(std::move(body));

    auto sessions = std::make_shared<TableModel>(
        "sessions", "session",
        std::vector<ColumnMeta>{
            {"session", "int", "fixed(8)", true, true},
            {"kind", "string", "fixed(6)", true, true},
            {"length", "string", "fixed(7)", true, true},
            {"status", "string", "fixed(9)", true, true},
        });
    sessions->apply_merge(queue_rows(0), MergePolicy::Replace);
    scene.sessions = sessions;
    auto sessions_table =
        std::make_unique<Table>(widget_config("sessions-table"), *sessions);
    auto sessions_body = std::make_unique<Stack>(widget_config("sessions-body"),
                                                Axis::Vertical);
    sessions_body->set_tracks(
        {Length::fill(), Length::cells(5), Length::fill()});
    sessions_body->add_child(
        std::make_unique<Label>(widget_config("sessions-headspace")));
    sessions_body->add_child(std::move(sessions_table));
    sessions_body->add_child(
        std::make_unique<Label>(widget_config("sessions-tailspace")));
    auto sessions_frame =
        std::make_unique<Frame>(widget_config("sessions-frame"));
    sessions_frame->set_title("Sessions — keyed queue");
    sessions_frame->set_padding(1);
    sessions_frame->add_child(std::move(sessions_body));

    auto workspace =
        std::make_unique<SplitPane>(widget_config("workspace"),
                                     Axis::Horizontal);
    workspace->set_weights({3, 2});
    workspace->set_minima({66, 44});
    workspace->add_child(std::move(timer_frame));
    workspace->add_child(std::move(sessions_frame));

    auto status = std::make_unique<StatusBar>(widget_config("status"));
    status->set_fields(nlohmann::json::array({
        nlohmann::json{{"id", "view"},
                        {"text", "timer"},
                        {"width", "auto"}},
        nlohmann::json{{"id", "session"},
                        {"text", ""},
                        {"width", "flex"}},
        nlohmann::json{{"id", "keys"},
                        {"text", kKeysHint},
                        {"width", "auto"},
                        {"align", "right"}},
    }));
    scene.status = status.get();

    auto title = std::make_unique<Label>(widget_config("title"));
    title->set_text(kTitleText);
    title->set_align(LabelAlign::Center);

    auto root = std::make_unique<Dock>(widget_config("timer-root"));
    root->set_edges({DockEdge::Top, DockEdge::Fill, DockEdge::Bottom});
    root->set_extents(
        {Length::cells(1), Length::fill(), Length::cells(1)});
    root->add_child(std::move(title));
    root->add_child(std::move(workspace));
    root->add_child(std::move(status));

    // Both surfaces measure 0x0 while idle and own their overlay roots,
    // so parking them here keeps the overlays inside the timer view.
    auto dialog = std::make_unique<Dialog>(widget_config("completion-dialog"));
    dialog->set_title("Focus session complete");
    dialog->set_body(
        "Session 1 logged 25:00 of focus.\nStart the 5:00 break now?");
    dialog->set_modal(true);
    dialog->set_actions(nlohmann::json::array({
        nlohmann::json{{"label", "Stop"},
                        {"command", ""},
                        {"role", "cancel"},
                        {"variant", "danger"}},
        nlohmann::json{{"label", "Skip"},
                        {"command", ""},
                        {"role", "ordinary"},
                        {"variant", "default"}},
        nlohmann::json{{"label", "Start"},
                        {"command", ""},
                        {"role", "default"},
                        {"variant", "primary"}},
    }));
    dialog->set_auto_open(false);
    scene.dialog = dialog.get();
    root->add_child(std::move(dialog));

    auto center =
        std::make_unique<NotificationCenter>(widget_config("notifications"));
    scene.center = center.get();
    root->add_child(std::move(center));

    scene.timer_root = std::move(root);

    // --- stats view ---------------------------------------------------------
    auto stats_block = std::make_unique<Stack>(widget_config("stats-block"),
                                               Axis::Vertical);
    stats_block->set_tracks(
        {Length::cells(1), Length::cells(1), Length::cells(1),
         Length::cells(1), Length::cells(1)});

    auto stats_completed =
        std::make_unique<Label>(widget_config("stats-completed"));
    stats_completed->set_text("sessions completed: 0");
    stats_completed->set_align(LabelAlign::Center);
    scene.stats_completed = stats_completed.get();
    stats_block->add_child(std::move(stats_completed));

    auto stats_focus = std::make_unique<Label>(widget_config("stats-focus"));
    stats_focus->set_text("focus minutes: 0");
    stats_focus->set_align(LabelAlign::Center);
    scene.stats_focus = stats_focus.get();
    stats_block->add_child(std::move(stats_focus));

    auto stats_break = std::make_unique<Label>(widget_config("stats-break"));
    stats_break->set_text("break minutes: 0");
    stats_break->set_align(LabelAlign::Center);
    scene.stats_break = stats_break.get();
    stats_block->add_child(std::move(stats_break));

    auto stats_next = std::make_unique<Label>(widget_config("stats-next"));
    stats_next->set_text("next up: break 05:00");
    stats_next->set_align(LabelAlign::Center);
    scene.stats_next = stats_next.get();
    stats_block->add_child(std::move(stats_next));

    auto goal = std::make_unique<ProgressBar>(widget_config("goal"));
    goal->set_label("focus today");
    goal->set_formatter("format_time");
    scene.goal = goal.get();
    stats_block->add_child(std::move(goal));

    auto stats_body = std::make_unique<Stack>(widget_config("stats-body"),
                                             Axis::Vertical);
    stats_body->set_tracks(
        {Length::fill(), Length::cells(5), Length::fill()});
    stats_body->add_child(
        std::make_unique<Label>(widget_config("stats-headspace")));
    stats_body->add_child(std::move(stats_block));
    stats_body->add_child(
        std::make_unique<Label>(widget_config("stats-tailspace")));

    auto stats_frame = std::make_unique<Frame>(widget_config("stats-frame"));
    stats_frame->set_title("Stats — focus today");
    stats_frame->set_padding(1);
    stats_frame->add_child(std::move(stats_body));

    auto stats_status =
        std::make_unique<StatusBar>(widget_config("stats-status"));
    stats_status->set_fields(nlohmann::json::array({
        nlohmann::json{{"id", "view"},
                        {"text", "stats"},
                        {"width", "auto"}},
        nlohmann::json{{"id", "session"},
                        {"text", ""},
                        {"width", "flex"}},
        nlohmann::json{{"id", "keys"},
                        {"text", kKeysHint},
                        {"width", "auto"},
                        {"align", "right"}},
    }));
    scene.stats_status = stats_status.get();

    auto stats_title = std::make_unique<Label>(widget_config("stats-title"));
    stats_title->set_text(kTitleText);
    stats_title->set_align(LabelAlign::Center);

    auto stats_root = std::make_unique<Dock>(widget_config("stats-root"));
    stats_root->set_edges({DockEdge::Top, DockEdge::Fill, DockEdge::Bottom});
    stats_root->set_extents(
        {Length::cells(1), Length::fill(), Length::cells(1)});
    stats_root->add_child(std::move(stats_title));
    stats_root->add_child(std::move(stats_frame));
    stats_root->add_child(std::move(stats_status));

    scene.stats_root = std::move(stats_root);
    return scene;
}

// Queue state plus every service the tick needs; all display values are
// derived from the clock, never accumulated.
struct Runtime {
    avui::Application& app;
    VirtualClock& clock;
    avui::render::FramePipeline& pipeline;
    LayoutEngine& layout;
    WidgetTree& tree;
    Scene scene;
    Widget* stats_root = nullptr;
    std::size_t index = 0;
    std::int64_t started_ms = 0;
    std::int64_t deadline_ms = 0;
    std::int64_t completed = 0;
    std::int64_t focus_seconds = 0;
    std::int64_t break_seconds = 0;
};

// Repaint every timer-view readout from the clock alone.
void refresh(Runtime& rt, std::int64_t now_ms) {
    const Session& session = kQueue[rt.index];
    const std::int64_t span_ms = rt.deadline_ms - rt.started_ms;
    const std::int64_t remaining_ms =
        std::max(std::int64_t{0}, rt.deadline_ms - now_ms);
    const std::int64_t remaining_display =
        (session.seconds * remaining_ms * 2 + span_ms) / (span_ms * 2);
    const std::int64_t elapsed_display = session.seconds - remaining_display;
    rt.scene.countdown->set_text(mmss(remaining_display));
    rt.scene.progress->set_range(
        0, static_cast<double>(session.seconds * 1000));
    rt.scene.progress->set_value(static_cast<double>(elapsed_display * 1000));
    rt.scene.caption->set_text(
        session.kind + " · session " + std::to_string(rt.index + 1) +
        " of " + std::to_string(kQueue.size()));
    rt.scene.status->set_field_text(
        "session", "session " + std::to_string(rt.index + 1) + "/" +
                       std::to_string(kQueue.size()) + " · " + session.kind);
}

// Read the stats view's retained state back onto its widgets.
void refresh_stats(Runtime& rt) {
    const nlohmann::json& state = rt.app.views().retained_state("stats");
    rt.scene.stats_completed->set_text(
        "sessions completed: " +
        std::to_string(state.at("sessions_completed").get<std::int64_t>()));
    rt.scene.stats_focus->set_text(
        "focus minutes: " +
        std::to_string(state.at("focus_minutes").get<std::int64_t>()));
    rt.scene.stats_break->set_text(
        "break minutes: " +
        std::to_string(state.at("break_minutes").get<std::int64_t>()));
    const Session& session = kQueue[rt.index];
    rt.scene.stats_next->set_text(
        "next up: " + session.kind + " " + mmss(session.seconds));
    rt.scene.goal->set_range(
        0, static_cast<double>(kGoalFocusMinutes * 60 * 1000));
    rt.scene.goal->set_value(static_cast<double>(
        state.at("focus_minutes").get<std::int64_t>() * 60 * 1000));
    rt.scene.stats_status->set_field_text(
        "session", "session " + std::to_string(rt.index + 1) + "/" +
                       std::to_string(kQueue.size()) + " · " + session.kind);
}

// Cross a session boundary: log it, arm the next one, and surface the
// completion through the dialog and the notification center.
void complete(Runtime& rt, std::int64_t now_ms) {
    const Session session = kQueue[rt.index];
    rt.completed += 1;
    if (session.kind == "work") {
        rt.focus_seconds += session.seconds;
    } else {
        rt.break_seconds += session.seconds;
    }
    rt.index += 1;
    const Session& next = kQueue[rt.index];
    rt.started_ms = now_ms;
    rt.deadline_ms = now_ms + next.seconds * 1000;

    rt.scene.sessions->apply_merge(queue_rows(rt.index), MergePolicy::Replace);

    avui::ViewRegistry& views = rt.app.views();
    views.set_retained_state(
        "timer", nlohmann::json{{"session", std::int64_t(rt.index + 1)},
                                 {"phase", next.kind}});
    views.set_retained_state(
        "stats", nlohmann::json{{"sessions_completed", rt.completed},
                                 {"focus_minutes", rt.focus_seconds / 60},
                                 {"break_minutes", rt.break_seconds / 60}});

    rt.scene.dialog->open("");
    rt.scene.center->post(NotificationRequest{
        mmss(session.seconds) + " of focus logged",
        NotificationSeverity::Success, false, false,
        "Session " + std::to_string(rt.completed) + " complete",
        std::int64_t{0}});
    rt.scene.center->post(NotificationRequest{
        "Session " + std::to_string(rt.index + 1) + " armed: " +
            next.kind + " " + mmss(next.seconds),
        NotificationSeverity::Info, false, false, "Queue advanced",
        std::int64_t{0}});
    rt.scene.center->post(NotificationRequest{
        "Stretch before the break",
        NotificationSeverity::Warning, false, false, "Posture check",
        std::int64_t{0}});
    refresh(rt, now_ms);
}

void tick(Runtime& rt) {
    const std::int64_t now_ms = rt.clock.now_ms();
    if (now_ms >= rt.deadline_ms) {
        complete(rt, now_ms);
    } else {
        refresh(rt, now_ms);
    }
}

// Retire the overlays, then activate the stats presentation root.
void switch_to_stats(Runtime& rt, const std::string& reason) {
    rt.scene.dialog->accept("");
    rt.scene.center->dismiss_all("view switch");
    refresh_stats(rt);
    avui::ViewRegistry& views = rt.app.views();
    views.activate("stats", reason);
    rt.tree.activate_view_root("stats-root", views.lifecycle_scope("stats"),
                              kStatsPrefix);
    // The swap unmounts the old base root, which clears the pipeline's
    // layout root; point it at the newly active view root.
    rt.pipeline.set_layout_root(rt.stats_root, &rt.layout);
}

std::string capture(avui::render::FramePipeline& pipeline,
                    avui::backend::HeadlessBackend& backend,
                    const std::string& label) {
    const std::optional<avui::render::FrameMetrics> metrics =
        pipeline.render_frame();
    if (!metrics.has_value() || !metrics->commit_succeeded) {
        throw std::runtime_error("focus timer frame did not commit: " + label);
    }
    return "=== timer: " + label + " ===\n" + backend.plain_text();
}

std::string render_story() {
    VirtualClock clock;
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{{120, 30}}};
    backend.initialize();
    avui::Application app{kAppId, clock};
    avui::render::FramePipeline pipeline{backend, clock};
    LayoutEngine layout{LayoutEngine::Config{4, std::nullopt}};
    avui::tags::TagIndex tag_index;
    avui::style::StyleEngine styles{
        avui::style::load_builtin_theme("avui-default"),
        backend.capabilities()};
    auto transforms = TransformRegistry::with_builtins();
    EventEmitter emitter{[&] { return app.next_sequence(); }, clock, kAppId};
    avui::commands::CommandRegistry commands{emitter};
    avui::focus::FocusManager focus{emitter};
    Router router{emitter, commands};

    WidgetTree::Config config;
    config.queue = &app.queue();
    config.tag_index = &tag_index;
    config.style_engine = &styles;
    config.focus = &focus;
    config.pipeline = &pipeline;
    // Python parity: opt the tree into its automatic layout-root sync. The
    // explicit set_layout_root calls below keep working — they push the
    // same pair the sync computes.
    config.layout_engine = &layout;
    config.scheduler = &app.scheduler();
    config.router = &router;
    config.emitter = &emitter;
    config.parent_scope = &app.root_scope();
    config.transforms = transforms.get();
    WidgetTree tree{std::move(config)};
    pipeline.set_sequence_source([&] { return app.next_sequence(); });
    pipeline.set_style_engine(&styles);
    router.set_focus_manager(&focus);

    Scene scene = compose_scene();
    avui::ViewRegistry& views = app.views();
    views.add("timer", nlohmann::json{{"session", std::int64_t{1}},
                                    {"phase", "work"}});
    views.add("stats", nlohmann::json{{"sessions_completed", std::int64_t{0}},
                                    {"focus_minutes", std::int64_t{0}},
                                    {"break_minutes", std::int64_t{0}}});
    views.activate("timer", "app start");
    Widget& timer_root_ref = tree.mount_view_root(
        std::move(scene.timer_root), views.lifecycle_scope("timer"),
        kTimerPrefix, true);
    Widget& stats_root_ref = tree.mount_view_root(
        std::move(scene.stats_root), views.lifecycle_scope("stats"),
        kStatsPrefix, false);
    pipeline.set_layout_root(&timer_root_ref, &layout);

    Runtime rt{app, clock, pipeline, layout, tree, std::move(scene)};
    rt.stats_root = &stats_root_ref;
    rt.started_ms = clock.now_ms();
    rt.deadline_ms = rt.started_ms + kQueue.front().seconds * 1000;

    app.scheduler().call_every(1000, [&rt] { tick(rt); });
    refresh(rt, clock.now_ms());
    app.drain(4096);

    std::vector<std::string> blocks;
    clock.advance_ms(kRunningAtMs);
    app.drain(4096);
    blocks.push_back(capture(pipeline, backend, "running"));

    clock.advance_ms(kCompletionAtMs - kRunningAtMs);
    app.drain(4096);
    blocks.push_back(capture(pipeline, backend, "completion"));

    switch_to_stats(rt, "focus complete");
    clock.advance_ms(1000);
    app.drain(4096);
    blocks.push_back(capture(pipeline, backend, "stats"));

    std::string output = kHeader + "\n\n";
    for (std::size_t index = 0; index < blocks.size(); ++index) {
        if (index > 0) {
            output += "\n\n";
        }
        output += blocks[index];
    }
    output += '\n';
    backend.shutdown();
    return output;
}

std::optional<std::string> read_fixture() {
    const std::string path =
        std::string(AVUI_EXAMPLES_FIXTURES_DIR) +
        "/focus-timer-frame.txt";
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
    std::cerr << "focus timer output differs from fixture: "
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

} // namespace

int main() {
    std::string actual;
    try {
        actual = render_story();
    } catch (const std::exception& error) {
        std::cerr << "focus timer failed: " << error.what() << "\n";
        return 1;
    }
    const std::optional<std::string> fixture = read_fixture();
    if (!fixture.has_value()) {
        std::cerr << "focus timer fixture is missing or empty under "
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
