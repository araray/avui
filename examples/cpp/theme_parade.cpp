// theme_parade — the C++ twin of examples/python/theme_parade.py: one
// composed scene rendered once per builtin catalog theme through a StyleEngine
// theme change, compared byte-for-byte against the golden fixture the Python
// twin captured. On success the fixture bytes are printed to stdout; on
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
#include <string_view>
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
#include <avui/style/engine.hpp>
#include <avui/style/markup.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_view.hpp>

namespace {

using avui::Attr;
using avui::Attrs;
using avui::Color;
using avui::Style;
using avui::VirtualClock;
using avui::Widget;
using avui::WidgetConfig;
using avui::WidgetTree;
using avui::data::ColumnMeta;
using avui::data::MergePolicy;
using avui::data::TableModel;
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
using avui::widgets::SplitPane;
using avui::widgets::Stack;
using avui::widgets::StatusBar;
using avui::widgets::Table;
using avui::widgets::TextDecorationSpan;
using avui::widgets::TextLineDecoration;
using avui::widgets::TextView;
using avui::style::CompiledTheme;
using avui::style::TokenTable;

const std::string kHeader =
    "AVUI theme parade — one deterministic scene, ten builtin themes";
const std::string kAddressPrefix =
    "avui://app/avui-theme-parade/view/main/widget/";

struct ShardRow {
    std::string shard;
    std::int64_t resident;
    std::string state;
};

const std::vector<ShardRow> kShards = {
    {"shard-1", 12'582'912, "ready"},
    {"shard-2", 40'263'193, "ready"},
    {"shard-3", 9'327'104, "degraded"},
    {"shard-4", 28'311'552, "migrating"},
    {"shard-5", 7'340'032, "draining"},
};

struct Gauge {
    std::string id;
    std::string label;
    double value;
};

const std::vector<Gauge> kGauges = {
    {"gauge-cpu", "fleet CPU", 64.0},
    {"gauge-warm", "warm shards", 25.0},
    {"gauge-health", "fleet health", 90.0},
};

const std::vector<std::string> kMarkupLines = {
    "[bold]bold[/] [italic]italic[/] attrs",
    "[accent]accent[/] [text]text[/] tokens",
    "[bold accent]bold + accent[/] combo",
};

Style attrs_style(Attrs bits) {
    Style style;
    style.attrs = bits;
    return style;
}

struct StyledLabel {
    std::string id;
    std::string text;
    std::optional<Style> style;
};

const std::vector<StyledLabel> kLabels = {
    {"label-plain", "instance style: plain", std::nullopt},
    {"label-bold", "instance style: bold",
     attrs_style(Attrs{} | Attr::Bold)},
    {"label-dim-italic", "instance style: dim + italic",
     attrs_style(Attrs{} | Attr::Dim | Attr::Italic)},
    {"label-reverse", "instance style: reverse",
     attrs_style(Attrs{} | Attr::Reverse)},
};

WidgetConfig widget_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    return config;
}

// Python bisect_left over the sorted grapheme byte offsets: the index of the
// first offset >= value. (The C++ markdown consumer keeps a private copy of
// this helper; the public seam exposes only the raw pieces.)
std::size_t bisect_left(const std::vector<std::size_t>& offsets,
                        std::size_t value) {
    return static_cast<std::size_t>(
        std::lower_bound(offsets.begin(), offsets.end(), value) -
        offsets.begin());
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
    TextView* markup_view = nullptr;
    std::shared_ptr<TableModel> shards; // the Table references it
};

Scene compose_scene() {
    auto root = std::make_unique<Dock>(widget_config("root"));
    auto title = std::make_unique<Label>(widget_config("title"));
    title->set_text("AVUI theme parade — one scene, ten builtin themes");
    title->set_align(LabelAlign::Center);

    // --- fleet table (keyed model, fixed-width string/int columns) ----------
    auto shards = std::make_shared<TableModel>(
        "shards", "shard",
        std::vector<ColumnMeta>{
            {"shard", "string", "fixed(8)", true, true},
            {"resident", "int", "fixed(11)", false, true},
            {"state", "string", "fixed(10)", true, true},
        });
    nlohmann::json batch = nlohmann::json::array();
    for (const ShardRow& row : kShards) {
        batch.push_back(nlohmann::json{
            {"shard", row.shard},
            {"resident", row.resident},
            {"state", row.state},
        });
    }
    shards->apply_merge(batch, MergePolicy::Replace);
    auto fleet =
        std::make_unique<Table>(widget_config("fleet-table"), *shards);
    auto fleet_frame = framed(
        "fleet", "Fleet — keyed table model", std::move(fleet),
        std::to_string(kShards.size()) +
            " shards · identity stable across merges");

    // --- gauges (static synthetic values) ----------------------------------
    auto gauges =
        std::make_unique<Stack>(widget_config("gauges"), Axis::Vertical);
    gauges->set_tracks(
        std::vector<Length>(kGauges.size(), Length::cells(4)));
    for (const Gauge& gauge : kGauges) {
        auto bar = std::make_unique<ProgressBar>(widget_config(gauge.id));
        bar->set_range(0, 100);
        bar->set_value(gauge.value);
        bar->set_label(gauge.label);
        gauges->add_child(std::move(bar));
    }
    auto gauges_frame =
        framed("gauges-frame", "SLOs", std::move(gauges));

    // --- markup swatch panel (spans re-parsed per theme) --------------------
    auto markup_view = std::make_unique<TextView>(widget_config("markup-view"));
    TextView* view = markup_view.get();
    auto markup_frame =
        framed("markup", "Markup — spans via parse_markup",
               std::move(markup_view), "attribute words + theme tokens");

    // --- instance-styled labels ---------------------------------------------
    auto labels = std::make_unique<Stack>(widget_config("instance-labels"),
                                        Axis::Vertical);
    labels->set_tracks(std::vector<Length>(kLabels.size(), Length::cells(2)));
    for (const StyledLabel& item : kLabels) {
        auto label = std::make_unique<Label>(widget_config(item.id));
        label->set_text(item.text);
        if (item.style.has_value()) {
            label->set_instance_style(*item.style);
        }
        labels->add_child(std::move(label));
    }
    auto labels_frame =
        framed("labels-frame", "Instance styles", std::move(labels),
               "per-widget Style overrides");

    auto left =
        std::make_unique<SplitPane>(widget_config("left"), Axis::Vertical);
    left->set_weights({3, 2});
    left->add_child(std::move(fleet_frame));
    left->add_child(std::move(gauges_frame));

    auto center =
        std::make_unique<SplitPane>(widget_config("center"), Axis::Vertical);
    center->set_weights({1, 1});
    center->add_child(std::move(markup_frame));
    center->add_child(std::move(labels_frame));

    auto workspace = std::make_unique<SplitPane>(widget_config("workspace"),
                                                 Axis::Horizontal);
    workspace->set_weights({3, 2});
    workspace->set_minima({64, 48});
    workspace->add_child(std::move(left));
    workspace->add_child(std::move(center));

    auto status = std::make_unique<StatusBar>(widget_config("status"));
    status->set_fields(nlohmann::json::array({
        nlohmann::json{{"id", "view"},
                        {"text", "theme parade"},
                        {"width", "auto"}},
        nlohmann::json{{"id", "themes"},
                        {"text", "10 builtin themes · one composed scene"},
                        {"width", "flex"}},
        nlohmann::json{{"id", "engine"},
                        {"text", "headless transaction"},
                        {"width", "auto"},
                        {"align", "right"}},
    }));

    root->set_edges({DockEdge::Top, DockEdge::Fill, DockEdge::Bottom});
    root->set_extents(
        {Length::cells(1), Length::fill(), Length::cells(1)});
    root->add_child(std::move(title));
    root->add_child(std::move(workspace));
    root->add_child(std::move(status));

    Scene scene;
    scene.root = std::move(root);
    scene.markup_view = view;
    scene.shards = std::move(shards);
    return scene;
}

// Map one parsed markup span to a TextView style part (attribute words first,
// then the theme-token color spans).
std::optional<std::string> span_part(const Style& style) {
    if (style.attrs.has(Attr::Bold)) {
        return std::string("swatch-bold");
    }
    if (style.attrs.has(Attr::Italic)) {
        return std::string("swatch-italic");
    }
    if (style.fg.has_value()) {
        return std::string("swatch-accent");
    }
    return std::nullopt;
}

// Project the markup swatch lines onto the view against the active tokens
// (AVUI-STY-009 consumer idiom: byte-domain spans become grapheme-domain
// TextView decorations).
void apply_markup(TextView& view, const TokenTable& tokens) {
    std::vector<std::string> texts;
    std::vector<std::vector<TextDecorationSpan>> span_sets;
    for (const std::string& markup : kMarkupLines) {
        const avui::style::MarkupResult result =
            avui::style::parse_markup(markup, tokens);
        std::vector<std::size_t> offsets;
        for (const avui::text::GraphemeCluster& cluster :
             avui::text::grapheme_clusters(result.text)) {
            offsets.push_back(cluster.byte_offset);
        }
        std::vector<TextDecorationSpan> spans;
        for (const avui::style::MarkupSpan& span : result.spans) {
            const std::optional<std::string> part = span_part(span.style);
            if (!part.has_value()) {
                continue;
            }
            const std::size_t begin = bisect_left(offsets, span.start);
            const std::size_t end = bisect_left(offsets, span.end);
            if (begin >= end) {
                continue;
            }
            spans.push_back(TextDecorationSpan{begin, end, *part});
        }
        texts.push_back(result.text);
        span_sets.push_back(std::move(spans));
    }

    std::string joined;
    for (std::size_t index = 0; index < texts.size(); ++index) {
        if (index > 0) {
            joined += '\n';
        }
        joined += texts[index];
    }
    view.set_text(joined);
    std::vector<TextLineDecoration> decorations;
    for (std::size_t index = 0; index < span_sets.size(); ++index) {
        if (span_sets[index].empty()) {
            continue;
        }
        decorations.push_back(TextLineDecoration{
            view.buffer().line(index).id, "swatch",
            std::move(span_sets[index])});
    }
    std::string error;
    if (!view.set_line_decorations(std::move(decorations), &error)) {
        throw std::runtime_error(
            "theme parade markup decorations were rejected: " + error);
    }
}

std::string color_text(const Color& color) {
    return "rgb(" + std::to_string(static_cast<int>(color.r)) + "," +
           std::to_string(static_cast<int>(color.g)) + "," +
           std::to_string(static_cast<int>(color.b)) + ")";
}

// One compact palette line derived from the compiled theme.
std::string legend(const CompiledTheme& theme) {
    std::string out = "palette: " + theme.name + " · " + theme.version +
                       " · glyphs: " +
                       std::string(avui::style::glyph_set_kind_name(
                           theme.requested_glyph_set)) +
                       " · ";
    const std::vector<std::string> names = theme.tokens.names();
    if (names.empty()) {
        return out + "tokens: none (markup words render literally)";
    }
    for (const std::string& name : names) {
        const Style* style = theme.tokens.find(name);
        if (style == nullptr) {
            continue;
        }
        out += name;
        out += '=';
        bool needs_space = false;
        if (style->fg.has_value()) {
            out += color_text(*style->fg);
            needs_space = true;
        }
        if (style->bg.has_value()) {
            if (needs_space) {
                out += ' ';
            }
            out += "bg:";
            out += color_text(*style->bg);
        }
        out += ' ';
    }
    if (!out.empty() && out.back() == ' ') {
        out.pop_back();
    }
    return out;
}

std::optional<std::string> read_fixture() {
    const std::string path =
        std::string(AVUI_EXAMPLES_FIXTURES_DIR) +
        "/theme-parade-frame.txt";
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
    std::cerr << "theme parade output differs from fixture: "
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

std::string render_parade() {
    VirtualClock clock;
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{{120, 30}}};
    backend.initialize();
    avui::Application app{"avui-theme-parade", clock};
    avui::render::FramePipeline pipeline{backend, clock};
    LayoutEngine layout{LayoutEngine::Config{4, std::nullopt}};
    avui::tags::TagIndex tag_index;
    const std::vector<std::string> names = avui::style::builtin_theme_names();
    avui::style::StyleEngine styles{
        avui::style::load_builtin_theme(names.front()),
        backend.capabilities()};
    EventEmitter emitter{[&] { return app.next_sequence(); }, clock,
                         "avui-theme-parade"};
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

    std::string output = kHeader + "\n\n";
    for (std::size_t index = 0; index < names.size(); ++index) {
        const std::string& name = names[index];
        CompiledTheme theme = avui::style::load_builtin_theme(name);
        if (index > 0) {
            styles.apply_theme_change(theme, nullptr);
        }
        apply_markup(*scene.markup_view, styles.tokens());
        app.drain(4096);
        if (index > 0) {
            clock.advance_ms(1000);
        }
        const std::optional<avui::render::FrameMetrics> metrics =
            pipeline.render_frame();
        if (!metrics.has_value() || !metrics->commit_succeeded) {
            throw std::runtime_error(
                "theme parade frame did not commit for " + name);
        }
        if (index > 0) {
            output += "\n\n";
        }
        output += backend.plain_text();
        output += '\n';
        output += legend(theme);
    }
    output += '\n';
    backend.shutdown();
    return output;
}

} // namespace

int main() {
    std::string actual;
    try {
        actual = render_parade();
    } catch (const std::exception& error) {
        std::cerr << "theme parade failed: " << error.what() << "\n";
        return 1;
    }
    const std::optional<std::string> fixture = read_fixture();
    if (!fixture.has_value()) {
        std::cerr << "theme parade fixture is missing or empty under "
                  << AVUI_EXAMPLES_FIXTURES_DIR << "\n";
        return 1;
    }
    if (actual == *fixture) {
        std::cout.write(fixture->data(), static_cast<std::streamsize>(
                                           fixture->size()));
        std::cout.flush();
        return 0;
    }
    return report_mismatch(actual, *fixture);
}
