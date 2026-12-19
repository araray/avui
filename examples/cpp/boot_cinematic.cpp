// boot_cinematic — the C++ twin of examples/python/boot_cinematic.py: a
// scheduler-driven system-boot cinematic on one virtual clock. One
// call_every boot tick plus one call_at late-device event drive the spinner
// catalog grid, three determinate ProgressBar gauges, and a tail-following
// typewriter boot log; the printed filmstrip captures four frames (t=0, a
// mid-animation frame, the settled t=1200 frame, and one final
// reduced-motion frame). The output is compared byte-for-byte against the
// golden fixture the Python twin captured; on success the fixture bytes
// are printed to stdout, on mismatch a diff summary goes to stderr and the
// exit code is nonzero.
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
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/engine.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/spinner_catalog.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/text_view.hpp>

namespace {

using avui::VirtualClock;
using avui::Widget;
using avui::WidgetConfig;
using avui::WidgetTree;
using avui::EventEmitter;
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
using avui::widgets::SpinnerRegistry;
using avui::widgets::SplitPane;
using avui::widgets::Stack;
using avui::widgets::StatusBar;
using avui::widgets::TextView;

const std::string kTitle =
    "AVUI boot cinematic — one virtual clock, ten spinners, three gauges";
constexpr const char* kAppId = "avui-boot-cinematic";
const std::string kAddressPrefix =
    "avui://app/avui-boot-cinematic/view/main/widget/";

// One boot tick every 100 ms of virtual time; the sequence settles at
// t=1200 (12 ticks), and the reduced-motion frame is captured at t=1300.
constexpr std::int64_t kTickMs = 100;
constexpr std::int64_t kTotalTicks = 12;
constexpr std::int64_t kLateDeviceMs = 1100;
constexpr std::int64_t kReducedMotionExtraMs = 100;

// The boot log script streams typewriter-style over the first kStreamTicks
// ticks; the late udev line is a one-shot call_at event at t=1100.
constexpr std::int64_t kStreamTicks = 10;
const std::string kBootScript =
    "[  0.000] avui: kernel handoff accepted\n"
    "[  0.100] avui: scheduler tick armed (100 ms)\n"
    "[  0.200] core: layout engine online\n"
    "[  0.300] core: widget tree mounted\n"
    "[  0.400] disk: root filesystem checked\n"
    "[  0.500] disk: 3 volumes replayed\n"
    "[  0.600] net:   loopback carrier up\n"
    "[  0.700] net:   link-local addresses set\n"
    "[  0.800] avui: spinner catalog registered\n"
    "[  0.900] avui: progress gauges attached\n"
    "[  1.000] avui: boot log streaming";
const std::string kLateDeviceLine =
    "\n[  1.100] late:  udev replay finished";

const std::vector<std::string> kGaugeLabels = {"kernel", "services", "login"};
constexpr std::size_t kSpinnerNameWidth = 20;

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
    TextView* spinner_view = nullptr;
    std::vector<ProgressBar*> bars;
    TextView* log_view = nullptr;
    StatusBar* status = nullptr;
};

Scene compose_scene() {
    auto root = std::make_unique<Dock>(widget_config("root"));
    auto title = std::make_unique<Label>(widget_config("title"));
    title->set_text(kTitle);
    title->set_align(LabelAlign::Center);

    // --- spinner grid: every builtin catalog entry, one line each -----
    auto spinner_view =
        std::make_unique<TextView>(widget_config("spinner-view"));
    TextView* spinner_view_ptr = spinner_view.get();
    auto spinners_frame =
        framed("spinners", "Spinners — builtin catalog",
               std::move(spinner_view),
               "registry frame_at · call_every(100 ms)");

    // --- gauges: three determinate bars filling 0-100 --------------
    auto gauges =
        std::make_unique<Stack>(widget_config("gauges"), Axis::Vertical);
    gauges->set_tracks(
        std::vector<Length>(kGaugeLabels.size(), Length::cells(1)));
    std::vector<ProgressBar*> bars;
    for (const std::string& name : kGaugeLabels) {
        auto bar =
            std::make_unique<ProgressBar>(widget_config("gauge-" + name));
        bar->set_range(0, 100);
        bar->set_value(0);
        bar->set_label(name);
        bars.push_back(bar.get());
        gauges->add_child(std::move(bar));
    }
    auto gauges_frame = framed("gauges-frame",
                              "Boot progress — gauges 0-100",
                              std::move(gauges));

    // --- boot log: typewriter stream with a pinned tail -----------
    auto log_view = std::make_unique<TextView>(widget_config("boot-log"));
    log_view->set_follow(true);
    TextView* log_view_ptr = log_view.get();
    auto log_frame = framed("log-frame", "Boot log — typewriter stream",
                           std::move(log_view), "append_bytes · follow tail");

    auto right =
        std::make_unique<SplitPane>(widget_config("right"), Axis::Vertical);
    right->set_weights({1, 2});
    right->add_child(std::move(gauges_frame));
    right->add_child(std::move(log_frame));

    auto workspace = std::make_unique<SplitPane>(widget_config("workspace"),
                                                Axis::Horizontal);
    workspace->set_weights({2, 3});
    workspace->set_minima({24, 40});
    workspace->add_child(std::move(spinners_frame));
    workspace->add_child(std::move(right));

    auto status = std::make_unique<StatusBar>(widget_config("status"));
    status->set_fields(nlohmann::json::array({
        nlohmann::json{{"id", "phase"},
                        {"text", "boot t=0ms"},
                        {"width", "auto"}},
        nlohmann::json{{"id", "probe"},
                        {"text", "probing devices"},
                        {"width", "flex"},
                        {"state", "loading"}},
        nlohmann::json{{"id", "clock"},
                        {"text", "virtual clock"},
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
    scene.spinner_view = spinner_view_ptr;
    scene.bars = std::move(bars);
    scene.log_view = log_view_ptr;
    scene.status = status_ptr;
    return scene;
}

// Scheduler-driven boot animation over the application's virtual clock.
// One call_every tick advances the gauges, the spinner grid, the
// typewriter log, and the status phase field; one call_at one-shot delivers
// the late udev line. Under the scheduler's reduced-motion preference the
// catalog freezes to each spinner's first frame and nothing else advances.
class BootSequence {
  public:
    BootSequence(avui::Application& application, Scene& scene)
        : application_(application),
          scene_(scene),
          registry_(avui::widgets::default_spinner_registry()),
          names_(registry_.names()),
          stream_cursor_(0),
          stream_total_(kBootScript.size()),
          stream_chunk_(stream_total_ / static_cast<std::size_t>(
                                            kStreamTicks)) {
        refresh_spinners(0);
        application_.scheduler().call_every(kTickMs, [this] { on_tick(); });
        application_.scheduler().call_at(
            kLateDeviceMs, [this] { on_late_device_scan(); });
    }

    std::int64_t tick_count() const { return tick_count_; }

  private:
    void refresh_spinners(std::int64_t phase) {
        std::string text;
        for (const std::string& name : names_) {
            const std::string* frame = registry_.frame_at(name, phase);
            if (frame == nullptr) {
                throw std::runtime_error(
                    "boot cinematic spinner missing from catalog: " + name);
            }
            if (!text.empty()) {
                text += '\n';
            }
            text += name;
            if (name.size() < kSpinnerNameWidth) {
                text.append(kSpinnerNameWidth - name.size(), ' ');
            }
            text += ' ';
            text += *frame;
        }
        scene_.spinner_view->set_text(text);
    }

    void on_tick() {
        if (application_.scheduler().reduced_motion()) {
            // Reduced motion (A11Y-006): freeze the catalog at each
            // spinner's first frame; the settled screen stays static.
            refresh_spinners(0);
            return;
        }
        tick_count_ += 1;
        const std::int64_t tick = tick_count_;
        for (ProgressBar* bar : scene_.bars) {
            bar->set_value(static_cast<double>(tick * 100 / kTotalTicks));
        }
        stream_tick(tick);
        refresh_spinners(tick);
        scene_.status->set_field_text(
            "phase", "boot t=" + std::to_string(tick * kTickMs) + "ms");
    }

    void stream_tick(std::int64_t tick) {
        if (stream_cursor_ >= stream_total_) {
            return;
        }
        const bool finish = tick >= kStreamTicks;
        const std::size_t end =
            finish ? stream_total_
                   : std::min(stream_total_, stream_cursor_ + stream_chunk_);
        scene_.log_view->append_bytes(
            kBootScript.substr(stream_cursor_, end - stream_cursor_));
        stream_cursor_ = end;
        if (end >= stream_total_) {
            scene_.log_view->finish_stream();
        }
    }

    void on_late_device_scan() {
        scene_.log_view->append_bytes(kLateDeviceLine);
        scene_.log_view->finish_stream();
    }

    avui::Application& application_;
    Scene& scene_;
    SpinnerRegistry& registry_;
    std::vector<std::string> names_;
    std::int64_t tick_count_ = 0;
    std::size_t stream_cursor_ = 0;
    std::size_t stream_total_ = 0;
    std::size_t stream_chunk_ = 0;
};

std::optional<std::string> read_fixture() {
    const std::string path =
        std::string(AVUI_EXAMPLES_FIXTURES_DIR) +
        "/boot-cinematic-frame.txt";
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
    std::cerr << "boot cinematic output differs from fixture: "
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

std::string render_boot() {
    VirtualClock clock;
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{{120, 30}}};
    backend.initialize();
    avui::Application app{kAppId, clock};
    avui::render::FramePipeline pipeline{backend, clock};
    LayoutEngine layout{LayoutEngine::Config{4, std::nullopt}};
    avui::tags::TagIndex tag_index;
    const std::vector<std::string> theme_names =
        avui::style::builtin_theme_names();
    avui::style::StyleEngine styles{
        avui::style::load_builtin_theme(theme_names.front()),
        backend.capabilities()};
    EventEmitter emitter{[&] { return app.next_sequence(); }, clock,
                         kAppId};
    avui::commands::CommandRegistry commands{emitter};
    avui::focus::FocusManager focus{emitter};
    Router router{emitter, commands};

    WidgetTree::Config config;
    config.queue = &app.queue();
    config.tag_index = &tag_index;
    config.style_engine = &styles;
    config.focus = &focus;
    config.pipeline = &pipeline;
    config.scheduler = &app.scheduler();
    config.router = &router;
    config.emitter = &emitter;
    config.parent_scope = &app.root_scope();
    config.address_prefix = kAddressPrefix;
    WidgetTree tree{std::move(config)};
    pipeline.set_sequence_source([&] { return app.next_sequence(); });
    pipeline.set_style_engine(&styles);
    router.set_focus_manager(&focus);

    Scene scene = compose_scene();
    Widget& root_ref = tree.mount_root(std::move(scene.root));
    pipeline.set_layout_root(&root_ref, &layout);
    app.drain(4096);

    BootSequence boot{app, scene};
    app.drain(4096);

    std::string output = kTitle + "\n\n";
    bool first_section = true;
    auto capture = [&](const std::string& label) {
        const std::optional<avui::render::FrameMetrics> metrics =
            pipeline.render_frame();
        if (!metrics.has_value() || !metrics->commit_succeeded) {
            throw std::runtime_error(
                "boot cinematic frame did not commit at " + label);
        }
        if (!first_section) {
            output += "\n\n";
        }
        first_section = false;
        output += "=== boot " + label + " ===\n";
        output += backend.plain_text();
    };

    capture("t=0");
    for (std::int64_t step = 1; step <= kTotalTicks; ++step) {
        clock.advance_ms(kTickMs);
        app.drain(4096);
        const std::int64_t moment = step * kTickMs;
        if (moment == kTickMs * kTotalTicks / 2 ||
            moment == kTickMs * kTotalTicks) {
            capture("t=" + std::to_string(moment));
        }
    }

    app.scheduler().set_reduced_motion(true);
    clock.advance_ms(kReducedMotionExtraMs);
    app.drain(4096);
    capture("t=" +
            std::to_string(kTotalTicks * kTickMs + kReducedMotionExtraMs) +
            " reduced-motion");

    output += '\n';
    backend.shutdown();
    return output;
}

} // namespace

int main() {
    std::string actual;
    try {
        actual = render_boot();
    } catch (const std::exception& error) {
        std::cerr << "boot cinematic failed: " << error.what() << "\n";
        return 1;
    }
    const std::optional<std::string> fixture = read_fixture();
    if (!fixture.has_value()) {
        std::cerr << "boot cinematic fixture is missing or empty under "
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
