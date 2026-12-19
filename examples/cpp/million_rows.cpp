// million_rows — the C++ twin of examples/python/million_rows.py: a
// one-million-row virtualized table rendered headlessly through a scripted
// crawl/jump/settle scroll, compared byte-for-byte against the golden
// fixture the Python twin captured. On success the fixture bytes are
// printed to stdout; on mismatch a diff summary goes to stderr and the
// exit code is nonzero.
//
// The laziness showpiece of the example gallery: a custom Widget grid
// backed by a virtual model of 1,000,000 logical rows. The model stores
// nothing — row content and stable keys are pure functions of the row
// index — so no million widgets are ever created. Each frame the widget
// asks the public virtualization primitives (compute_visible_range +
// for_each_visible_row from avui::widgets) for the bounded render
// window (viewport plus a two-row overscan), realizes only those rows,
// and paints only the viewport; the scroll anchor is a KeyedScrollAnchor,
// so the position is keyed identity rather than an offset.
#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <functional>
#include <iostream>
#include <iterator>
#include <memory>
#include <optional>
#include <set>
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
#include <avui/render/canvas.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/render/style.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/virtualization.hpp>

namespace {

using avui::Attr;
using avui::Attrs;
using avui::EventEmitter;
using avui::InvalidationClass;
using avui::Painter;
using avui::Point;
using avui::Rect;
using avui::Style;
using avui::VirtualClock;
using avui::Widget;
using avui::WidgetConfig;
using avui::WidgetTree;
using avui::events::Router;
using avui::layout::DockEdge;
using avui::layout::LayoutEngine;
using avui::layout::Length;
using avui::widgets::Dock;
using avui::widgets::Frame;
using avui::widgets::KeyedScrollAnchor;
using avui::widgets::Label;
using avui::widgets::LabelAlign;
using avui::widgets::RowIndex;
using avui::widgets::StatusBar;
using avui::widgets::VisibleRange;

const std::string kHeader =
    "AVUI million rows — one million logical rows, one materialized window";
const std::string kAddressPrefix =
    "avui://app/avui-million-rows/view/main/widget/";

constexpr std::uint64_t kRowCount = 1'000'000;
constexpr std::int64_t kJumpRow = 999'981;
constexpr std::int64_t kCrawlRows = 3;
constexpr std::uint32_t kOverscan = 2;

constexpr std::array<const char*, 7> kStates = {
    "ready", "syncing", "compact", "repair", "idle", "drain", "audit",
};

constexpr std::array<const std::string_view, 3> kScript = {
    "crawl", "jump", "settle",
};

const std::string kTopLabel = "=== rows: top ===";
const std::string kJumpLabel =
    "=== rows: jump to " + std::to_string(kJumpRow) + " ===";

// Byte-identical to the Python twin's HEADER_LINE (leading blank padding).
constexpr std::string_view kHeaderLine = "      ROW KEY          WGT STATE";

Style attrs_style(Attrs bits) {
    Style style;
    style.attrs = bits;
    return style;
}

WidgetConfig widget_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    return config;
}

// The virtual model: 1,000,000 rows computed by index, never stored.
// row_line realizes one row on demand and accounts it against the current
// frame, so the demo can prove how few rows any frame touched.
class LazyLedger {
  public:
    explicit LazyLedger(std::uint64_t row_count) : row_count_(row_count) {}

    std::uint64_t row_count() const { return row_count_; }

    // Open one frame's materialization accounting window.
    void begin_frame() { frame_rows_.clear(); }
    // Distinct rows realized since the last begin_frame.
    std::size_t frame_materialized() const { return frame_rows_.size(); }

    // Stable row identity, derived from the row index.
    std::string key_text(RowIndex row) const {
        char buffer[16];
        std::snprintf(buffer, sizeof buffer, "row-%07u",
                      static_cast<unsigned>(row));
        return buffer;
    }
    nlohmann::json key_at(RowIndex row) const {
        return nlohmann::json(key_text(row));
    }

    // Realize one row's display line on demand (the lazy seam).
    std::string row_line(RowIndex row) {
        frame_rows_.insert(row);
        const std::string key = key_text(row);
        const int weight = static_cast<int>((row * 37ULL) % 997);
        char buffer[64];
        std::snprintf(buffer, sizeof buffer, "%9u %s %3d %s",
                      static_cast<unsigned>(row), key.c_str(), weight,
                      state_at(row));
        return buffer;
    }

    // Resolve a stable key back to its row (identity → position).
    std::optional<RowIndex> find_key(const nlohmann::json& key) const {
        if (!key.is_string()) {
            return std::nullopt;
        }
        const std::string& text = key.get_ref<const std::string&>();
        if (text.size() != 11 || text.compare(0, 4, "row-") != 0) {
            return std::nullopt;
        }
        std::uint32_t row = 0;
        for (std::size_t index = 4; index < text.size(); ++index) {
            const char digit = text[index];
            if (digit < '0' || digit > '9') {
                return std::nullopt;
            }
            row = row * 10 + static_cast<std::uint32_t>(digit - '0');
        }
        if (row >= row_count_) {
            return std::nullopt;
        }
        return row;
    }

  private:
    static const char* state_at(RowIndex row) {
        return kStates[static_cast<std::size_t>(row % kStates.size())];
    }

    std::uint64_t row_count_;
    std::set<RowIndex> frame_rows_;
};

// A grid that realizes only the visible window plus its overscan.
class VirtualizedTable : public Widget {
  public:
    VirtualizedTable(WidgetConfig config, LazyLedger* model,
                     KeyedScrollAnchor* anchor)
        : Widget(std::move(config)), model_(model), anchor_(anchor) {}

    // Flag the grid for repaint after a scripted scroll move.
    void note_scroll_moved() { mark_invalidated(InvalidationClass::Paint); }

  protected:
    void on_paint(Painter& painter) const override {
        const Rect content = content_rect();
        if (content.empty()) {
            return;
        }
        painter.fill(content, resolved_style());
        const std::int64_t viewport =
            std::max<std::int64_t>(0,
                                    static_cast<std::int64_t>(
                                        content.size.height) -
                                        2);

        painter.write_text(content.origin, kHeaderLine,
                          attrs_style(Attrs{} | Attr::Bold));

        // The render window: viewport plus overscan, clamped to the model.
        // Only these rows are ever realized — one million rows never are.
        const VisibleRange visible = avui::widgets::compute_visible_range(
            model_->row_count(), anchor_->row(), viewport, kOverscan);
        avui::widgets::for_each_visible_row(
            visible, model_->row_count(),
            [this](RowIndex row) { model_->row_line(row); });

        for (RowIndex row = visible.first; row < visible.end(); ++row) {
            const std::int32_t y =
                content.origin.y + 1 +
                static_cast<std::int32_t>(row - visible.first);
            painter.write_text(Point{content.origin.x, y},
                               model_->row_line(row), Style{});
        }

        char counts[48];
        std::snprintf(counts, sizeof counts, "%u/%llu rows",
                      static_cast<unsigned>(visible.count),
                      static_cast<unsigned long long>(
                          model_->row_count()));
        painter.write_text(Point{content.origin.x, content.bottom() - 1},
                           counts, attrs_style(Attrs{} | Attr::Dim));
    }

  private:
    LazyLedger* model_;
    KeyedScrollAnchor* anchor_;
};

// The three-beat scripted scroll, one beat per scheduler tick.
class ScrollProgram {
  public:
    ScrollProgram(LazyLedger* model, VirtualizedTable* table,
                   KeyedScrollAnchor* anchor)
        : model_(model), table_(table), anchor_(anchor) {}

    int beats() const { return beats_; }
    std::size_t peak() const { return peak_; }
    void fold_materialized(std::size_t materialized) {
        if (materialized > peak_) {
            peak_ = materialized;
        }
    }

    // One call_every tick: play the next scripted move.
    void beat() {
        if (beats_ >= static_cast<int>(kScript.size())) {
            return;
        }
        const std::string_view step =
            kScript[static_cast<std::size_t>(beats_)];
        beats_ += 1;
        const RowIndex before = anchor_->row();
        if (step == "crawl") {
            anchor_->scroll_by(kCrawlRows, model_->row_count(),
                               key_at_fn());
        } else if (step == "jump") {
            anchor_->scroll_to(kJumpRow, model_->row_count(),
                               key_at_fn());
        } else {
            anchor_->reanchor(model_->row_count(), key_at_fn(),
                              find_key_fn());
        }
        if (anchor_->row() != before) {
            table_->note_scroll_moved();
        }
    }

  private:
    KeyedScrollAnchor::KeyAt key_at_fn() {
        return [this](RowIndex row) { return model_->key_at(row); };
    }
    KeyedScrollAnchor::FindKey find_key_fn() {
        return [this](const nlohmann::json& key) {
            return model_->find_key(key);
        };
    }

    LazyLedger* model_;
    VirtualizedTable* table_;
    KeyedScrollAnchor* anchor_;
    int beats_ = 0;
    std::size_t peak_ = 0;
};

struct Scene {
    std::unique_ptr<Widget> root;
    VirtualizedTable* table = nullptr;
};

// Build the shared document: title, framed grid, status bar.
Scene compose_scene(std::unique_ptr<VirtualizedTable> table) {
    Scene scene;
    scene.table = table.get();

    auto root = std::make_unique<Dock>(widget_config("root"));
    auto title = std::make_unique<Label>(widget_config("title"));
    title->set_text("AVUI million rows — virtualized ledger");
    title->set_align(LabelAlign::Center);

    auto frame = std::make_unique<Frame>(widget_config("ledger-frame"));
    frame->set_title("Ledger — 1000000 logical rows");
    frame->set_padding(1);
    frame->add_child(std::move(table));

    auto status = std::make_unique<StatusBar>(widget_config("status"));
    status->set_fields(nlohmann::json::array({
        nlohmann::json{{"id", "view"},
                        {"text", "million rows"},
                        {"width", "auto"}},
        nlohmann::json{
            {"id", "rows"},
            {"text", "1000000 logical rows · only the window painted"},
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
    root->add_child(std::move(frame));
    root->add_child(std::move(status));

    scene.root = std::move(root);
    return scene;
}

// Render one frame; return how many distinct rows it materialized.
std::size_t render_once(avui::render::FramePipeline& pipeline,
                        LazyLedger& model, bool expect_commit) {
    model.begin_frame();
    const std::optional<avui::render::FrameMetrics> metrics =
        pipeline.render_frame();
    if (!metrics.has_value()) {
        if (expect_commit) {
            throw std::runtime_error("million rows frame did not commit");
        }
        return 0;
    }
    if (!metrics->commit_succeeded) {
        throw std::runtime_error("million rows frame did not commit");
    }
    return model.frame_materialized();
}

std::string render_ledger() {
    VirtualClock clock;
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{{120, 30}}};
    backend.initialize();
    avui::Application app{"avui-million-rows", clock};
    avui::render::FramePipeline pipeline{backend, clock};
    LayoutEngine layout{LayoutEngine::Config{4, std::nullopt}};
    avui::tags::TagIndex tag_index;
    EventEmitter emitter{[&] { return app.next_sequence(); }, clock,
                         "avui-million-rows"};
    avui::commands::CommandRegistry commands{emitter};
    avui::focus::FocusManager focus{emitter};
    Router router{emitter, commands};

    LazyLedger model{kRowCount};
    KeyedScrollAnchor anchor;
    Scene scene =
        compose_scene(std::make_unique<VirtualizedTable>(
            widget_config("ledger-table"), &model, &anchor));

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

    ScrollProgram program{&model, scene.table, &anchor};
    app.scheduler().call_every(1000, [&program] { program.beat(); });

    program.fold_materialized(render_once(pipeline, model, true));
    const std::string top_text = backend.plain_text();

    std::string jump_text;
    for (const std::string_view step : kScript) {
        clock.advance_ms(1000);
        app.drain(4096);
        program.fold_materialized(
            render_once(pipeline, model, step != "settle"));
        if (step == "jump") {
            jump_text = backend.plain_text();
        }
    }

    // The settle beat re-resolved the anchor key; it must land back on the
    // jump row — stable keyed identity, not a positional reset.
    if (program.beats() != static_cast<int>(kScript.size()) ||
        anchor.row() != static_cast<RowIndex>(kJumpRow)) {
        throw std::runtime_error(
            "million rows scroll script did not play in order");
    }
    if (!anchor.key().has_value() ||
        *anchor.key() != model.key_at(static_cast<RowIndex>(kJumpRow))) {
        throw std::runtime_error("million rows anchor lost its stable key");
    }

    const std::string key_line =
        "key stable row=0 key=" + model.key_text(0) +
        " -> row=" + std::to_string(anchor.row()) +
        " key=" + anchor.key()->get<std::string>();
    const std::string timing_line =
        "materialized " + std::to_string(program.peak()) + " of " +
        std::to_string(kRowCount) + " rows in " +
        std::to_string(program.beats()) + " ticks";
    std::string output = kHeader + "\n\n";
    output += kTopLabel + "\n" + top_text;
    output += "\n\n";
    output += kJumpLabel + "\n" + jump_text;
    output += "\n\n";
    output += key_line + "\n" + timing_line + "\n";
    backend.shutdown();
    return output;
}

std::optional<std::string> read_fixture() {
    const std::string path =
        std::string(AVUI_EXAMPLES_FIXTURES_DIR) +
        "/million-rows-frame.txt";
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
    std::cerr << "million rows output differs from fixture: "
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
        actual = render_ledger();
    } catch (const std::exception& error) {
        std::cerr << "million rows failed: " << error.what() << "\n";
        return 1;
    }
    const std::optional<std::string> fixture = read_fixture();
    if (!fixture.has_value()) {
        std::cerr << "million rows fixture is missing or empty under "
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
