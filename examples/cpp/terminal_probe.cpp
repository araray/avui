// terminal_probe — the C++ twin of examples/python/terminal_probe.py: the
// backend capability negotiation report, rendered headlessly and compared
// byte-for-byte against the golden fixture the Python twin captured. On
// success the fixture bytes are printed to stdout; on mismatch a diff
// summary goes to stderr and the exit code is nonzero.
//
// The scene reads the backend's own negotiated CapabilityProfile
// (backend.capabilities(), the immutable `avui.caps/v1` record) and
// renders it as a report: a Frame titled "terminal capability probe"
// whose Tabs view stack holds one two-column capability → value table per
// group (input, output, color, text, geometry). The deterministic run
// walks every page through set_active_index, capturing one frame per
// page, then prints the machine-readable key=value summary block with one
// line per real profile field plus the derived negotiation flags
// (truecolor, osc52, pixel_mouse, kitty_keyboard). No StyleEngine is
// installed on either twin, so frames render with plain ASCII borders.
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

#include <avui/backend/capabilities.hpp>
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
#include <avui/tags/index.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/table.hpp>

namespace {

using avui::ColorLevel;
using avui::VirtualClock;
using avui::Widget;
using avui::WidgetConfig;
using avui::WidgetTree;
using avui::EventEmitter;
using avui::events::Router;
using avui::layout::DockEdge;
using avui::layout::LayoutEngine;
using avui::layout::Length;
using avui::data::ColumnMeta;
using avui::data::MergePolicy;
using avui::data::TableModel;
using avui::widgets::Dock;
using avui::widgets::Frame;
using avui::widgets::Label;
using avui::widgets::LabelAlign;
using avui::widgets::StatusBar;
using avui::widgets::Table;
using avui::widgets::Tabs;
using avui::backend::AmbiguousWidth;
using avui::backend::CapabilityProfile;
using avui::backend::ClipboardMode;
using avui::backend::KeyboardProtocol;
using avui::backend::MouseMode;
using avui::backend::PixelSize;

const std::string kHeader =
    "AVUI terminal probe — headless capability negotiation report";
const std::string kAddressPrefix =
    "avui://app/avui-terminal-probe/view/main/widget/";
const std::string kFrameTitle = "terminal capability probe";
const std::string kSummaryTitle = "=== summary ===";

// The canonical enum spellings live in a file-local serializer inside
// avui::backend; the public seam exposes the raw enums, so this example
// keeps its own spelling table (mirroring the Python twin's `.value`
// strings and the house precedent of the example-local bisect_left).
std::string color_level_name(ColorLevel level) {
    switch (level) {
    case ColorLevel::Mono:
        return "mono";
    case ColorLevel::Colors8:
        return "8";
    case ColorLevel::Colors16:
        return "16";
    case ColorLevel::Colors256:
        return "256";
    case ColorLevel::TrueColor:
        return "truecolor";
    }
    return "8";
}

std::string mouse_mode_name(MouseMode mode) {
    switch (mode) {
    case MouseMode::None:
        return "none";
    case MouseMode::X10:
        return "x10";
    case MouseMode::Sgr1006:
        return "sgr1006";
    case MouseMode::ButtonEvent1002:
        return "button-event-1002";
    case MouseMode::AnyMotion1003:
        return "any-motion-1003";
    case MouseMode::Pixel1016:
        return "pixel-1016";
    }
    return "none";
}

std::string keyboard_protocol_name(KeyboardProtocol protocol) {
    switch (protocol) {
    case KeyboardProtocol::Legacy:
        return "legacy";
    case KeyboardProtocol::Kitty:
        return "kitty";
    }
    return "legacy";
}

std::string clipboard_mode_name(ClipboardMode mode) {
    switch (mode) {
    case ClipboardMode::None:
        return "none";
    case ClipboardMode::Osc52:
        return "osc52";
    }
    return "none";
}

std::string ambiguous_width_name(AmbiguousWidth width) {
    switch (width) {
    case AmbiguousWidth::Narrow:
        return "narrow";
    case AmbiguousWidth::Wide:
        return "wide";
    }
    return "narrow";
}

// One report cell for a boolean capability.
std::string yes_no(bool value) { return value ? "yes" : "no"; }

// One report cell for a discovery list (empty means none completed).
std::string joined(const std::vector<std::string>& values) {
    std::string out;
    for (std::size_t index = 0; index < values.size(); ++index) {
        if (index > 0) {
            out += ',';
        }
        out += values[index];
    }
    return out.empty() ? std::string("none") : out;
}

// One report cell for the affirmed pixel geometry.
std::string pixel_text(const std::optional<PixelSize>& pixel) {
    if (!pixel.has_value()) {
        return "none";
    }
    return std::to_string(pixel->width) + "x" + std::to_string(pixel->height);
}

std::string size_text(const avui::Size& size) {
    return std::to_string(size.width) + "x" + std::to_string(size.height);
}

struct CapsRow {
    std::string capability;
    std::string value;
};

struct CapsPage {
    std::string name;
    std::vector<CapsRow> rows;
};

// Project the negotiated profile onto the report's tab pages.
std::vector<CapsPage> capability_pages(const CapabilityProfile& caps) {
    return {
        {"input",
         {{"mouse mode", mouse_mode_name(caps.input.mouse)},
          {"pixel mouse (1016)",
           yes_no(caps.input.mouse == MouseMode::Pixel1016)},
          {"focus events", yes_no(caps.input.focus_events)},
          {"bracketed paste", yes_no(caps.input.bracketed_paste)},
          {"keyboard protocol",
           keyboard_protocol_name(caps.input.keyboard_protocol)},
          {"kitty keyboard",
           yes_no(caps.input.keyboard_protocol == KeyboardProtocol::Kitty)}}},
        {"output",
         {{"cursor control", yes_no(caps.output.cursor_control)},
          {"cursor shape", yes_no(caps.output.cursor_shape)},
          {"window title", yes_no(caps.output.title)},
          {"hyperlinks (OSC 8)", yes_no(caps.output.hyperlinks)},
          {"clipboard (OSC 52)",
           clipboard_mode_name(caps.output.clipboard)},
          {"synchronized output",
           yes_no(caps.output.synchronized_output)}}},
        {"color",
         {{"color depth", color_level_name(caps.color.level)},
          {"truecolor",
           yes_no(caps.color.level == ColorLevel::TrueColor)},
          {"NO_COLOR honored", yes_no(caps.color.no_color)},
          {"default colors", yes_no(caps.color.default_colors)}}},
        {"text",
         {{"bold", yes_no(caps.attributes.bold)},
          {"dim", yes_no(caps.attributes.dim)},
          {"italic", yes_no(caps.attributes.italic)},
          {"underline", yes_no(caps.attributes.underline)},
          {"reverse", yes_no(caps.attributes.reverse)},
          {"blink", yes_no(caps.attributes.blink)},
          {"strike", yes_no(caps.attributes.strike)},
          {"utf-8", yes_no(caps.unicode.utf8)},
          {"emoji wide", yes_no(caps.unicode.emoji_wide)},
          {"ambiguous width",
           ambiguous_width_name(caps.unicode.ambiguous_width)}}},
        {"geometry",
         {{"terminal size", size_text(caps.size)},
          {"in-band resize (DEC 2048)",
           yes_no(caps.size_capabilities.in_band_resize)},
          {"pixel geometry", pixel_text(caps.size_capabilities.pixel_size)},
          {"discovery sources", joined(caps.discovery.sources)},
          {"probes completed", joined(caps.discovery.probes)},
          {"probe timeout",
           std::to_string(caps.discovery.probe_timeout_ms) + " ms"}}},
    };
}

// The machine-readable block: one key=value line per real field.
std::vector<std::string> summary_lines(const CapabilityProfile& caps) {
    std::vector<std::string> lines = {
        "backend.name=" + caps.backend.name,
        "backend.version=" + caps.backend.version,
        "terminal.term=" + caps.terminal.term,
        "terminal.program=" + caps.terminal.program,
        "terminal.profile=" + caps.terminal.profile,
        "terminal.cache_key=" + caps.terminal.cache_key,
        "size=" + size_text(caps.size),
        "size_capabilities.in_band_resize=" +
            yes_no(caps.size_capabilities.in_band_resize),
        "size_capabilities.pixel_size=" +
            pixel_text(caps.size_capabilities.pixel_size),
        "color.level=" + color_level_name(caps.color.level),
        std::string("truecolor=") +
            yes_no(caps.color.level == ColorLevel::TrueColor),
        std::string("color.no_color=") + yes_no(caps.color.no_color),
        std::string("color.default_colors=") +
            yes_no(caps.color.default_colors),
        std::string("attributes.bold=") + yes_no(caps.attributes.bold),
        std::string("attributes.dim=") + yes_no(caps.attributes.dim),
        std::string("attributes.italic=") + yes_no(caps.attributes.italic),
        std::string("attributes.underline=") +
            yes_no(caps.attributes.underline),
        std::string("attributes.reverse=") + yes_no(caps.attributes.reverse),
        std::string("attributes.blink=") + yes_no(caps.attributes.blink),
        std::string("attributes.strike=") + yes_no(caps.attributes.strike),
        std::string("unicode.utf8=") + yes_no(caps.unicode.utf8),
        std::string("unicode.emoji_wide=") + yes_no(caps.unicode.emoji_wide),
        std::string("unicode.ambiguous_width=") +
            ambiguous_width_name(caps.unicode.ambiguous_width),
        "input.mouse=" + mouse_mode_name(caps.input.mouse),
        std::string("pixel_mouse=") +
            yes_no(caps.input.mouse == MouseMode::Pixel1016),
        std::string("input.focus_events=") + yes_no(caps.input.focus_events),
        std::string("input.bracketed_paste=") +
            yes_no(caps.input.bracketed_paste),
        "input.keyboard_protocol=" +
            keyboard_protocol_name(caps.input.keyboard_protocol),
        std::string("kitty_keyboard=") +
            yes_no(caps.input.keyboard_protocol == KeyboardProtocol::Kitty),
        std::string("output.cursor_control=") +
            yes_no(caps.output.cursor_control),
        std::string("output.cursor_shape=") + yes_no(caps.output.cursor_shape),
        std::string("output.title=") + yes_no(caps.output.title),
        std::string("output.hyperlinks=") + yes_no(caps.output.hyperlinks),
        "output.clipboard=" + clipboard_mode_name(caps.output.clipboard),
        std::string("osc52=") +
            yes_no(caps.output.clipboard == ClipboardMode::Osc52),
        std::string("output.synchronized_output=") +
            yes_no(caps.output.synchronized_output),
        "discovery.sources=" + joined(caps.discovery.sources),
        "discovery.probes=" + joined(caps.discovery.probes),
        "discovery.probe_timeout_ms=" +
            std::to_string(caps.discovery.probe_timeout_ms),
    };
    return lines;
}

WidgetConfig widget_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    return config;
}

struct Scene {
    std::unique_ptr<Widget> root;
    Tabs* tabs = nullptr;
    StatusBar* status = nullptr;
    std::vector<std::shared_ptr<TableModel>> models; // Tables reference them
};

// Build the report document: title, the tabbed capability frame, status bar.
Scene compose_scene(const std::vector<CapsPage>& pages,
                    const CapabilityProfile& caps) {
    Scene scene;
    auto root = std::make_unique<Dock>(widget_config("root"));
    auto title = std::make_unique<Label>(widget_config("title"));
    title->set_text(kHeader);
    title->set_align(LabelAlign::Center);

    auto tabs = std::make_unique<Tabs>(widget_config("report-tabs"));
    Tabs* tabs_ptr = tabs.get();
    for (const CapsPage& page : pages) {
        auto model = std::make_shared<TableModel>(
            "caps-" + page.name, "capability",
            std::vector<ColumnMeta>{
                {"capability", "string", "fixed(28)", true, true},
                {"value", "string", "fixed(30)", true, true},
            });
        nlohmann::json batch = nlohmann::json::array();
        for (const CapsRow& row : page.rows) {
            batch.push_back(nlohmann::json{{"capability", row.capability},
                                          {"value", row.value}});
        }
        model->apply_merge(batch, MergePolicy::Replace);
        scene.models.push_back(model);
        tabs->add_child(std::make_unique<Table>(
            widget_config("caps-table-" + page.name), *model));
    }

    auto frame = std::make_unique<Frame>(widget_config("report-frame"));
    frame->set_title(kFrameTitle);
    frame->set_padding(1);
    frame->add_child(std::move(tabs));

    auto status = std::make_unique<StatusBar>(widget_config("status"));
    status->set_fields(nlohmann::json::array({
        nlohmann::json{{"id", "tab"},
                        {"text", pages.front().name},
                        {"width", "auto"}},
        nlohmann::json{{"id", "pages"},
                        {"text", std::to_string(pages.size()) +
                                     " capability pages · mounted view stack"},
                        {"width", "flex"}},
        nlohmann::json{{"id", "backend"},
                        {"text", caps.backend.name + " " +
                                     caps.backend.version},
                        {"width", "auto"},
                        {"align", "right"}},
    }));
    scene.status = status.get();

    root->set_edges({DockEdge::Top, DockEdge::Fill, DockEdge::Bottom});
    root->set_extents(
        {Length::cells(1), Length::fill(), Length::cells(1)});
    root->add_child(std::move(title));
    root->add_child(std::move(frame));
    root->add_child(std::move(status));

    scene.root = std::move(root);
    scene.tabs = tabs_ptr;
    return scene;
}

std::string render_probe() {
    VirtualClock clock;
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{{120, 30}}};
    backend.initialize();
    avui::Application app{"avui-terminal-probe", clock};
    avui::render::FramePipeline pipeline{backend, clock};
    LayoutEngine layout{LayoutEngine::Config{4, std::nullopt}};
    avui::tags::TagIndex tag_index;
    EventEmitter emitter{[&] { return app.next_sequence(); }, clock,
                         "avui-terminal-probe"};
    avui::commands::CommandRegistry commands{emitter};
    avui::focus::FocusManager focus{emitter};
    Router router{emitter, commands};

    const CapabilityProfile& caps = backend.capabilities();
    const std::vector<CapsPage> pages = capability_pages(caps);
    Scene scene = compose_scene(pages, caps);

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

    Widget& root_ref = tree.mount_root(std::move(scene.root));
    pipeline.set_layout_root(&root_ref, &layout);
    app.drain(4096);

    std::string output = kHeader + "\n\n";
    for (std::size_t index = 0; index < pages.size(); ++index) {
        const std::string& name = pages[index].name;
        scene.tabs->set_active_index(static_cast<std::int64_t>(index));
        scene.status->set_field_text("tab", name);
        app.drain(4096);
        if (index > 0) {
            // One frame per virtual tick (the house idiom): advance the
            // clock so the pipeline accepts the next frame boundary.
            clock.advance_ms(1000);
            app.drain(4096);
        }
        const std::optional<avui::render::FrameMetrics> metrics =
            pipeline.render_frame();
        if (!metrics.has_value() || !metrics->commit_succeeded) {
            throw std::runtime_error(
                "terminal probe frame did not commit for tab " + name);
        }
        if (index > 0) {
            output += "\n\n";
        }
        output += "=== tab " + name + " ===\n";
        output += backend.plain_text();
    }
    output += "\n\n";
    output += kSummaryTitle;
    output += '\n';
    const std::vector<std::string> lines = summary_lines(caps);
    for (std::size_t index = 0; index < lines.size(); ++index) {
        output += lines[index];
        output += '\n';
    }
    backend.shutdown();
    return output;
}

std::optional<std::string> read_fixture() {
    const std::string path =
        std::string(AVUI_EXAMPLES_FIXTURES_DIR) +
        "/terminal-probe-frame.txt";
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
    std::cerr << "terminal probe output differs from fixture: "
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
        actual = render_probe();
    } catch (const std::exception& error) {
        std::cerr << "terminal probe failed: " << error.what() << "\n";
        return 1;
    }
    const std::optional<std::string> fixture = read_fixture();
    if (!fixture.has_value()) {
        std::cerr << "terminal probe fixture is missing or empty under "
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
