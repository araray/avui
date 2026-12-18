// Native MarkdownView parsing, registry, projection, and navigation
// contracts (AVUI-WID-044, AVUI-WID-045) — byte-parity twin of
// python/tests/test_widgets_markdown_view.py (16 legs; the widget-worker
// round-trip leg is Python-only because the C++ twin parses inline).
#include <gtest/gtest.h>

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iterator>
#include <map>
#include <memory>
#include <set>
#include <stdexcept>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/focus/focus_manager.hpp>
#include <avui/render/canvas.hpp>
#include <avui/widget/registry.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/markdown_view.hpp>

namespace avui::widgets::test {
namespace {

WidgetConfig config(std::string id) {
    WidgetConfig value;
    value.id = std::move(id);
    return value;
}

const char* const kOriginAlpha = "test-markdown-view.alpha";
const char* const kOriginBeta = "test-markdown-view.beta";

// The exported marker spelling (parse_markup consumes the backslash escape).
const std::string kVisibleHeadMarker = "\xE2\x80\xA6 [block truncated]";
const std::string kVisibleTruncationPrefix = "\xE2\x86\x91 ";

std::vector<nlohmann::json> corpus_records() {
    const std::filesystem::path path =
        std::filesystem::path(AVUI_MARKDOWN_DATA_DIR) /
        "markdown_block_corpus.jsonl";
    std::ifstream input(path);
    std::string line;
    std::vector<nlohmann::json> records;
    while (std::getline(input, line)) {
        if (!line.empty()) {
            records.push_back(nlohmann::json::parse(line));
        }
    }
    return records;
}

nlohmann::json block_to_json(const markdown_block& block) {
    nlohmann::json lines = nlohmann::json::array();
    for (const std::string& line : block.lines) {
        lines.push_back(line);
    }
    nlohmann::json items = nlohmann::json::array();
    for (const markdown_list_item& item : block.list_items) {
        items.push_back(
            nlohmann::json::array({item.depth, item.marker, item.text}));
    }
    nlohmann::json rows = nlohmann::json::array();
    for (const std::vector<std::string>& row : block.table_rows) {
        nlohmann::json cells = nlohmann::json::array();
        for (const std::string& cell : row) {
            cells.push_back(cell);
        }
        rows.push_back(std::move(cells));
    }
    nlohmann::json out = nlohmann::json::object();
    out["ordinal"] = block.ordinal;
    out["kind"] = to_string(block.kind);
    out["lines"] = std::move(lines);
    out["heading_level"] = block.heading_level;
    out["list_items"] = std::move(items);
    out["language"] = block.language;
    out["table_rows"] = std::move(rows);
    out["truncated"] = block.truncated;
    out["slug"] = block.slug;
    out["byte_length"] = block.byte_length;
    out["quote_depth"] = block.quote_depth;
    return out;
}

markdown_block block_from_json(const nlohmann::json& payload) {
    markdown_block block;
    block.ordinal = payload.at("ordinal").get<std::int64_t>();
    if (!markdown_block_kind_from_string(payload.at("kind").get<std::string>(),
                                        block.kind)) {
        throw std::invalid_argument("markdown block kind is unknown");
    }
    for (const auto& line : payload.at("lines")) {
        block.lines.push_back(line.get<std::string>());
    }
    block.heading_level = payload.at("heading_level").get<std::size_t>();
    for (const auto& item : payload.at("list_items")) {
        block.list_items.push_back(
            markdown_list_item{item.at(0).get<std::size_t>(),
                                item.at(1).get<std::string>(),
                                item.at(2).get<std::string>()});
    }
    block.language = payload.at("language").get<std::string>();
    for (const auto& row : payload.at("table_rows")) {
        std::vector<std::string> cells;
        for (const auto& cell : row) {
            cells.push_back(cell.get<std::string>());
        }
        block.table_rows.push_back(std::move(cells));
    }
    block.truncated = payload.at("truncated").get<bool>();
    block.slug = payload.at("slug").get<std::string>();
    block.byte_length = payload.at("byte_length").get<std::int64_t>();
    block.quote_depth = payload.at("quote_depth").get<std::size_t>();
    return block;
}

std::string zero3(int index) {
    std::string digits = std::to_string(index);
    while (digits.size() < 3) {
        digits.insert(digits.begin(), '0');
    }
    return digits;
}

bool starts_with(const std::string& text, const std::string& prefix) {
    return text.size() >= prefix.size() &&
           text.compare(0, prefix.size(), prefix) == 0;
}

bool ends_with(const std::string& text, const std::string& suffix) {
    return text.size() >= suffix.size() &&
           text.compare(text.size() - suffix.size(), suffix.size(), suffix) ==
               0;
}

std::vector<std::string> split_lines(const std::string& text) {
    std::vector<std::string> lines;
    std::string current;
    for (const char character : text) {
        if (character == '\n') {
            lines.push_back(current);
            current.clear();
        } else {
            current += character;
        }
    }
    if (!current.empty()) {
        lines.push_back(current);
    }
    return lines;
}

std::size_t count_occurrences(const std::string& text,
                             const std::string& needle) {
    std::size_t count = 0;
    for (std::size_t at = text.find(needle); at != std::string::npos;
         at = text.find(needle, at + needle.size())) {
        ++count;
    }
    return count;
}

template <typename Call>
void expect_invalid_argument(Call call, const std::string& message) {
    try {
        call();
        ADD_FAILURE() << "expected std::invalid_argument: " << message;
    } catch (const std::invalid_argument& error) {
        EXPECT_STREQ(error.what(), message.c_str());
    }
}

std::vector<markdown_rendered_line> render_alpha(const markdown_block&) {
    return {markdown_rendered_line{"alpha", {}}};
}

std::vector<markdown_rendered_line> render_beta(const markdown_block&) {
    return {markdown_rendered_line{"beta", {}}};
}

std::vector<markdown_rendered_line> render_cobol(const markdown_block& block) {
    std::vector<markdown_rendered_line> lines;
    lines.push_back(
        markdown_rendered_line{"(cobol) ```" + block.language, {}});
    for (const std::string& line : block.lines) {
        lines.push_back(markdown_rendered_line{"(cobol) " + line, {}});
    }
    return lines;
}

std::vector<markdown_rendered_line> render_crash(const markdown_block&) {
    throw std::runtime_error("renderer fault");
}

class ClipboardFake final : public ClipboardService {
  public:
    bool write(std::string_view text) override {
        value = std::string(text);
        ++writes;
        return write_ok;
    }

    std::optional<std::string> read() override { return value; }

    std::string value;
    bool write_ok = true;
    int writes = 0;
};

struct MarkdownFixture : ::testing::Test {
    Queue queue;
    VirtualClock clock;
    std::uint64_t sequence = 0;
    EventEmitter emitter{[this] { return ++sequence; }, clock,
                         "markdown-view-test"};
    commands::CommandRegistry commands{emitter};
    focus::FocusManager focus{emitter};
    events::Router router{emitter, commands};
    ClipboardFake clipboard;
    std::vector<Event> widget_events;
    std::vector<std::string> diagnostics;
    std::unique_ptr<WidgetTree> tree;
    markdown_view* view = nullptr;

    void SetUp() override {
        router.set_focus_manager(&focus);
        WidgetTree::Config tree_config;
        tree_config.queue = &queue;
        tree_config.commands = &commands;
        tree_config.router = &router;
        tree_config.focus = &focus;
        tree_config.clipboard = &clipboard;
        tree_config.emitter = &emitter;
        tree_config.widget_event_sink = [this](const Event& event) {
            widget_events.push_back(event);
        };
        tree_config.diagnostic_sink = [this](std::string message) {
            diagnostics.push_back(std::move(message));
        };
        tree = std::make_unique<WidgetTree>(std::move(tree_config));
    }

    markdown_view& mount(
        const std::function<void(markdown_view&)>& configure = nullptr,
        std::int32_t width = 8, std::int32_t height = 4) {
        auto owner = std::make_unique<markdown_view>(config("view"));
        if (configure) {
            configure(*owner);
        }
        view = static_cast<markdown_view*>(&tree->mount_root(std::move(owner)));
        layout::LayoutContext layout;
        view->measure(layout, Size{width, height});
        view->arrange(layout, Rect{0, 0, width, height});
        router.set_roots({view});
        focus.push_scope(focus::ScopeConfig{"main", view});
        queue.drain();
        EXPECT_TRUE(focus.request_focus(*view, "test"));
        return *view;
    }

    Event key(std::string value) {
        return emitter.emit("input.key.pressed",
                            {{"key", std::move(value)}, {"repeat", false}});
    }

    bool has_diagnostic(const std::string& message) const {
        return std::find(diagnostics.begin(), diagnostics.end(), message) !=
               diagnostics.end();
    }
};

// -- parser corpus --------------------------------------------------------------

TEST(MarkdownParser, BlockCorpusChunkedFeedMatchesExpectedRecords) {
    const auto records = corpus_records();
    ASSERT_FALSE(records.empty());
    for (const nlohmann::json& record : records) {
        const std::string comment = record.at("comment").get<std::string>();
        markdown_parser parser;
        for (const auto& chunk : record.at("feed_chunks")) {
            parser.feed(chunk.get<std::string>());
        }
        nlohmann::json chunked = nlohmann::json::array();
        for (const markdown_block& block : parser.finish()) {
            chunked.push_back(block_to_json(block));
        }
        ASSERT_EQ(chunked, record.at("expected")) << comment;

        nlohmann::json round = nlohmann::json::array();
        for (const auto& entry : record.at("expected")) {
            round.push_back(block_to_json(block_from_json(entry)));
        }
        ASSERT_EQ(round, record.at("expected")) << comment;

        markdown_parser whole;
        whole.feed(record.at("text").get<std::string>());
        nlohmann::json whole_blocks = nlohmann::json::array();
        for (const markdown_block& block : whole.finish()) {
            whole_blocks.push_back(block_to_json(block));
        }
        const bool streaming_blank_sensitive =
            comment ==
                "continuation line merges into the last list item" ||
            comment ==
                "ordered markers, ten-cap, and a hostile long marker merge";
        EXPECT_TRUE(streaming_blank_sensitive ||
                    whole_blocks == record.at("expected"))
            << comment;
    }
}

// -- registry (WID-045) -------------------------------------------------------

TEST(MarkdownRegistry, ReportsExactDuplicateOverrideAndFullDiagnostics) {
    markdown_block_registry registry;
    ASSERT_TRUE(
        registry.register_renderer("dup", render_alpha, kOriginAlpha).ok);
    const markdown_registry_result duplicate =
        registry.register_renderer("dup", render_beta, kOriginBeta);
    EXPECT_FALSE(duplicate.ok);
    EXPECT_EQ(
        duplicate.diagnostic,
        "markdown.renderer.duplicate: 'dup' is already registered "
        "(existing origin 'test-markdown-view.alpha', incoming origin "
        "'test-markdown-view.beta')");
    const markdown_registry_result override =
        registry.register_renderer("dup", render_beta, kOriginBeta, true);
    EXPECT_TRUE(override.ok);
    EXPECT_EQ(
        override.diagnostic,
        "markdown.renderer.override: 'dup' registration replaced "
        "(existing origin 'test-markdown-view.alpha', incoming origin "
        "'test-markdown-view.beta')");
    const markdown_renderer_entry* replaced = registry.renderer("dup");
    ASSERT_NE(replaced, nullptr);
    EXPECT_EQ(replaced->origin, std::string(kOriginBeta));
    const auto replaced_lines = replaced->render(markdown_block{});
    ASSERT_EQ(replaced_lines.size(), 1u);
    EXPECT_EQ(replaced_lines.front().markup, "beta");

    const markdown_registry_result invalid =
        registry.register_renderer("Bad!", render_alpha, kOriginAlpha);
    EXPECT_FALSE(invalid.ok);
    EXPECT_EQ(
        invalid.diagnostic,
        "markdown.renderer.invalid-name: 'Bad!' must be lowercase "
        "letters, digits, or hyphens (64 bytes maximum)");

    markdown_block_registry full;
    for (int index = 0; index < 64; ++index) {
        ASSERT_TRUE(full.register_renderer("r" + zero3(index), render_alpha,
                                         kOriginAlpha)
                        .ok);
    }
    const markdown_registry_result overflow =
        full.register_renderer("r-overflow", render_alpha, kOriginAlpha);
    EXPECT_FALSE(overflow.ok);
    EXPECT_EQ(overflow.diagnostic,
              "markdown.renderer.full: renderer table is full (64 entries)");

    markdown_block_registry kinds;
    ASSERT_TRUE(
        kinds.register_renderer("alpha", render_alpha, kOriginAlpha).ok);
    ASSERT_TRUE(kinds.register_renderer("beta", render_beta, kOriginBeta).ok);
    ASSERT_TRUE(kinds
                   .register_block(markdown_block_kind::heading, "alpha")
                   .ok);
    const markdown_registry_result bound =
        kinds.register_block(markdown_block_kind::heading, "beta");
    EXPECT_FALSE(bound.ok);
    EXPECT_EQ(
        bound.diagnostic,
        "markdown.block.duplicate: 'heading' is already bound "
        "(existing origin 'test-markdown-view.alpha', incoming origin "
        "'test-markdown-view.beta')");
    const markdown_registry_result rebound =
        kinds.register_block(markdown_block_kind::heading, "beta",
                             kDefaultMarkdownBlockBytes, true);
    EXPECT_TRUE(rebound.ok);
    EXPECT_EQ(
        rebound.diagnostic,
        "markdown.block.override: 'heading' binding replaced "
        "(existing renderer 'alpha', incoming renderer 'beta')");
    const auto heading_binding =
        kinds.binding(markdown_block_kind::heading);
    ASSERT_TRUE(heading_binding.has_value());
    EXPECT_EQ(heading_binding->renderer, "beta");
    EXPECT_EQ(heading_binding->max_bytes, kDefaultMarkdownBlockBytes);

    markdown_block_registry adapters;
    ASSERT_TRUE(adapters
                     .register_renderer("alpha", render_alpha, kOriginAlpha)
                     .ok);
    ASSERT_TRUE(adapters
                     .register_renderer("beta", render_beta, kOriginBeta)
                     .ok);
    ASSERT_TRUE(
        adapters.register_highlight_adapter("Python", "alpha").ok);
    const markdown_registry_result duplicate_adapter =
        adapters.register_highlight_adapter("PYTHON", "beta");
    EXPECT_FALSE(duplicate_adapter.ok);
    EXPECT_EQ(
        duplicate_adapter.diagnostic,
        "markdown.adapter.duplicate: 'python' is already registered "
        "(existing origin 'test-markdown-view.alpha', incoming origin "
        "'test-markdown-view.beta')");
    const markdown_registry_result override_adapter =
        adapters.register_highlight_adapter("  PyThOn  ", "beta", true);
    EXPECT_TRUE(override_adapter.ok);
    EXPECT_EQ(
        override_adapter.diagnostic,
        "markdown.adapter.override: 'python' adapter replaced "
        "(existing renderer 'alpha', incoming renderer 'beta')");
    const markdown_renderer_entry* adapter =
        adapters.adapter("python");
    ASSERT_NE(adapter, nullptr);
    EXPECT_EQ(adapter->origin, std::string(kOriginBeta));
    EXPECT_EQ(adapters.max_bytes(markdown_block_kind::heading),
              kDefaultMarkdownBlockBytes);

    markdown_block_registry saturated;
    ASSERT_TRUE(saturated
                     .register_renderer("alpha", render_alpha, kOriginAlpha)
                     .ok);
    for (int index = 0; index < 64; ++index) {
        ASSERT_TRUE(saturated
                       .register_highlight_adapter("a" + zero3(index),
                                                   "alpha")
                       .ok);
    }
    const markdown_registry_result overflow_adapter =
        saturated.register_highlight_adapter("a-overflow", "alpha");
    EXPECT_FALSE(overflow_adapter.ok);
    EXPECT_EQ(overflow_adapter.diagnostic,
              "markdown.adapter.full: highlight adapter table is full "
              "(64 entries)");
}

// The Python twin also exercises dynamically typed argument failures
// (non-string names, non-registry arguments, boolean caps); C++ mirrors
// the statically rejected subset only.
TEST(MarkdownRegistryDeath, ArgumentFailuresAreTypedAndContextual) {
    markdown_block_registry registry;
    ASSERT_TRUE(
        registry.register_renderer("alpha", render_alpha, kOriginAlpha).ok);

    expect_invalid_argument(
        [&] {
            (void)register_markdown_renderer("x", markdown_renderer{},
                                             kOriginAlpha, false, &registry);
        },
        "markdown renderer must be callable");
    expect_invalid_argument(
        [&] {
            (void)register_markdown_block(markdown_block_kind::heading,
                                          "missing",
                                          kDefaultMarkdownBlockBytes, false,
                                          &registry);
        },
        "markdown block renderer 'missing' is not registered");
    for (const std::size_t cap : {std::size_t{255}, std::size_t{1048577}}) {
        expect_invalid_argument(
            [&] {
                (void)register_markdown_block(markdown_block_kind::heading,
                                              "alpha", cap, false,
                                              &registry);
            },
            "markdown block byte cap is outside its supported range");
    }
    for (const std::string& language :
         {std::string("   "), std::string(65, 'y')}) {
        expect_invalid_argument(
            [&] {
                (void)register_markdown_highlight_adapter(
                    language, "alpha", false, &registry);
            },
            "markdown highlight adapter language is outside its supported "
            "range");
    }
    expect_invalid_argument(
        [&] {
            (void)register_markdown_highlight_adapter("py", "missing", false,
                                                     &registry);
        },
        "markdown highlight adapter renderer 'missing' is not registered");
}

// -- widget argument boundary ---------------------------------------------------

// The Python twin also exercises constructor and setter TYPE failures and
// the link/block dataclass validators (dynamically typed); the C++ twin
// is statically typed, so this leg mirrors the normalization behavior and
// the closed kind domain only.
TEST(MarkdownView, ArgumentBoundaryIsStructured) {
    markdown_view view(config("md"));

    EXPECT_TRUE(view.set_max_blocks(1));
    EXPECT_EQ(view.max_blocks(), 16);
    EXPECT_TRUE(view.set_max_blocks(1000000000));
    EXPECT_EQ(view.max_blocks(), 4096);
    EXPECT_TRUE(view.set_highlight_theme(std::string(300, 'x')));
    EXPECT_EQ(view.highlight_theme().size(), 64u);

    markdown_block_kind kind = markdown_block_kind::paragraph;
    EXPECT_FALSE(markdown_block_kind_from_string("bogus", kind));
}

// -- projection bounds ----------------------------------------------------------

TEST(MarkdownView, BlockBoundEvictsTheHeadAndMarksTruncation) {
    markdown_view view(config("evict"));
    EXPECT_TRUE(view.set_max_blocks(16));
    for (int index = 0; index < 40; ++index) {
        view.append_markdown("# h" + std::to_string(index) + "\n\n");
    }
    const nlohmann::json report = view.inspect().at("markdown_view");
    EXPECT_EQ(report.at("block_count"), 16);
    EXPECT_EQ(report.at("truncated_blocks"), 24);
    EXPECT_EQ(report.at("pending_bytes"), 0);
    const std::string exported = view.export_text();
    EXPECT_TRUE(
        starts_with(exported, kVisibleTruncationPrefix + "24 blocks truncated\n"));
    EXPECT_EQ(split_lines(exported).size(), 17u);

    view.set_markdown("");
    const nlohmann::json reset = view.inspect().at("markdown_view");
    EXPECT_EQ(reset.at("block_count"), 0);
    EXPECT_EQ(reset.at("truncated_blocks"), 0);
    EXPECT_EQ(view.export_text(), "");
}

TEST(MarkdownView, OversizedBlocksHeadTruncateWithVisibleMarker) {
    markdown_view view(config("huge"));
    const std::string run(22000, 'x');
    std::string document;
    for (int index = 0; index < 4; ++index) {
        if (index > 0) {
            document += "\n";
        }
        document += run;
    }
    document += "\n";
    view.set_markdown(document);
    const std::string exported = view.export_text();
    EXPECT_EQ(count_occurrences(exported, run), 3u);
    EXPECT_TRUE(ends_with(exported, kVisibleHeadMarker + "\n"));
    const nlohmann::json report = view.inspect().at("markdown_view");
    EXPECT_EQ(report.at("render_failures"), 0);
    EXPECT_EQ(report.at("truncated_blocks"), 0);

    const auto records = corpus_records();
    const nlohmann::json* record = nullptr;
    for (const nlohmann::json& item : records) {
        if (item.at("comment").get<std::string>().find(
                "clamps to the header") != std::string::npos) {
            record = &item;
            break;
        }
    }
    ASSERT_NE(record, nullptr);
    markdown_view wide(config("wide"));
    wide.set_markdown(record->at("text").get<std::string>());
    EXPECT_NE(wide.export_text().find(kVisibleHeadMarker), std::string::npos);
    EXPECT_EQ(wide.inspect().at("markdown_view").at("render_failures"), 0);
}

TEST(MarkdownView, FloodAppendStaysBoundedAndFast) {
    markdown_view view(config("flood"));
    const auto started = std::chrono::steady_clock::now();
    for (int index = 0; index < 8192; ++index) {
        view.append_markdown("# h" + std::to_string(index) + "\n\n");
    }
    const double elapsed =
        std::chrono::duration<double>(std::chrono::steady_clock::now() -
                                      started)
            .count();
    EXPECT_LT(elapsed, 30.0);
    const nlohmann::json report = view.inspect().at("markdown_view");
    EXPECT_EQ(report.at("block_count"), 256);
    EXPECT_EQ(report.at("truncated_blocks"), 8192 - 256);
    EXPECT_EQ(report.at("pending_bytes"), 0);
    EXPECT_EQ(report.at("pending_text_bytes"), 0);
    EXPECT_EQ(split_lines(view.export_text()).size(), 257u);
}

// -- TOC, anchors, links --------------------------------------------------------

TEST_F(MarkdownFixture, TocAndAnchorNavigationUseDeduplicatedSlugs) {
    markdown_view& view = mount();
    EXPECT_TRUE(view.set_toc(true));
    view.set_markdown(
        "## Section One\n\npara\n\n## Section Two\n\n## Section Two\n");
    const auto entries = view.toc_entries();
    ASSERT_EQ(entries.size(), 3u);
    EXPECT_EQ(entries[0].level, 2u);
    EXPECT_EQ(entries[0].title, "Section One");
    EXPECT_EQ(entries[0].slug, "section-one");
    EXPECT_EQ(entries[1].level, 2u);
    EXPECT_EQ(entries[1].title, "Section Two");
    EXPECT_EQ(entries[1].slug, "section-two");
    EXPECT_EQ(entries[2].level, 2u);
    EXPECT_EQ(entries[2].title, "Section Two");
    EXPECT_EQ(entries[2].slug, "section-two-2");
    EXPECT_TRUE(view.goto_anchor("section-two-2"));
    EXPECT_EQ(view.scroll_line(), 3u);

    EXPECT_TRUE(view.set_anchors(false));
    EXPECT_FALSE(view.goto_anchor("section-one"));
    EXPECT_TRUE(has_diagnostic(
        "markdown-view.goto_anchor: anchors are disabled"));
    EXPECT_TRUE(view.set_anchors(true));
    EXPECT_FALSE(view.goto_anchor("missing"));
    EXPECT_TRUE(has_diagnostic(
        "markdown-view.goto_anchor: anchor 'missing' is not retained"));

    commands::CommandContext context;
    context.target = &view;
    const commands::CommandResult moved = commands.invoke(
        "markdown.goto_anchor", {{"slug", "section-one"}}, context);
    ASSERT_EQ(moved.status, commands::CommandStatus::Completed);
    EXPECT_EQ(view.scroll_line(), 0u);
    const commands::CommandResult failed = commands.invoke(
        "markdown.goto_anchor", {{"slug", ""}}, context);
    EXPECT_EQ(failed.status, commands::CommandStatus::Failed);
}

TEST(MarkdownView, TocEntriesClampAtTheBound) {
    markdown_view view(config("clamped"));
    EXPECT_TRUE(view.set_max_blocks(
        static_cast<std::int64_t>(kMaxMarkdownBlocks)));
    EXPECT_TRUE(view.set_toc(true));
    for (int index = 0; index < 300; ++index) {
        view.append_markdown("# h" + std::to_string(index) + "\n\n");
    }
    EXPECT_EQ(view.toc_entries().size(), kMaxMarkdownTocEntries);
    EXPECT_EQ(view.toc_truncated(), 44u);
    EXPECT_TRUE(view.set_toc(false));
    EXPECT_TRUE(view.toc_entries().empty());
    EXPECT_EQ(view.toc_truncated(), 0u);
}

TEST_F(MarkdownFixture, EnterEmitsLinkIntentWithoutAnyOtherLinkAction) {
    markdown_view& view = mount();
    view.set_markdown(
        "[alpha](https://one.example/a)\n\n[beta](https://two.example/b)\n");
    widget_events.clear();
    router.dispatch_input(key("Enter"));

    ASSERT_EQ(widget_events.size(), 1u);
    EXPECT_EQ(widget_events.front().type, "markdown.link_activated");
    nlohmann::json expected = nlohmann::json::object();
    expected["ordinal"] = 0;
    expected["url"] = "https://one.example/a";
    expected["line_id"] = view.buffer().line(0).id;
    EXPECT_EQ(widget_events.front().payload, expected);

    EXPECT_TRUE(view.activate_link(1));
    EXPECT_FALSE(view.activate_link(99));
    commands::CommandContext context;
    context.target = &view;
    const commands::CommandResult selected = commands.invoke(
        "markdown.activate_link", {{"ordinal", 1}}, context);
    ASSERT_EQ(selected.status, commands::CommandStatus::Completed);
    const commands::CommandResult missing = commands.invoke(
        "markdown.activate_link", {{"ordinal", 99}}, context);
    EXPECT_EQ(missing.status, commands::CommandStatus::Failed);

    widget_events.clear();
    view.set_markdown("plain text without links\n");
    router.dispatch_input(key("Enter"));
    std::size_t intents = 0;
    for (const Event& event : widget_events) {
        if (event.type == "markdown.link_activated") {
            ++intents;
        }
    }
    EXPECT_EQ(intents, 0u);
}

TEST(MarkdownView, MissingAdapterDegradesToPlainTextWithMarker) {
    markdown_view view(config("fence"));
    view.set_markdown("```python\nprint(1)\n```\n");
    EXPECT_NE(view.export_text().find(kMarkdownUnhighlightedSuffix),
             std::string::npos);

    ASSERT_TRUE(register_markdown_renderer("cobol-render", render_cobol,
                                         "test-markdown-view.cobol")
                    .ok);
    ASSERT_TRUE(register_markdown_highlight_adapter("  CoBoL  ", "cobol-render")
                    .ok);
    view.set_markdown("```cobol\nDISPLAY 1.\n```\n");
    const std::string exported = view.export_text();
    EXPECT_NE(exported.find("(cobol) ```cobol"), std::string::npos);
    EXPECT_NE(exported.find("(cobol) DISPLAY 1."), std::string::npos);
    EXPECT_EQ(exported.find(kMarkdownUnhighlightedSuffix), std::string::npos);
}

TEST(MarkdownView, RendererCrashFallsBackToUnknownAndCountsFailure) {
    ASSERT_TRUE(register_markdown_renderer("crash-render", render_crash,
                                         "test-markdown-view.crash")
                    .ok);
    const markdown_registry_result bound =
        register_markdown_block(markdown_block_kind::paragraph,
                                "crash-render", kDefaultMarkdownBlockBytes,
                                true);
    EXPECT_TRUE(bound.ok);
    markdown_view view(config("crash"));
    view.set_markdown("plain words\n");
    EXPECT_TRUE(starts_with(view.export_text(), "(unknown) plain words\n"));
    EXPECT_EQ(view.inspect().at("markdown_view").at("render_failures"), 1);
    // Restore the built-in paragraph binding before judging the healed view,
    // so a failed expectation above cannot poison later legs.
    const markdown_registry_result restored =
        register_markdown_block(markdown_block_kind::paragraph, "paragraph",
                                 kDefaultMarkdownBlockBytes, true);
    EXPECT_TRUE(restored.ok);
    markdown_view healed(config("healed"));
    healed.set_markdown("plain words\n");
    EXPECT_EQ(healed.export_text(), "plain words\n");
    EXPECT_EQ(healed.inspect().at("markdown_view").at("render_failures"), 0);
}

TEST(MarkdownView, FullDocumentProjectionMatchesTheCorpusShape) {
    const auto records = corpus_records();
    ASSERT_FALSE(records.empty());
    const nlohmann::json& record = records.front();
    markdown_view view(config("document"));
    view.set_markdown(record.at("text").get<std::string>());
    const std::string expected =
        "# Title\n"
        "Intro with bold text.\n"
        "- one\n"
        "- two\n"
        "  - nested\n"
        "```python (unhighlighted)\n"
        "print(1)\n"
        "> quoted words\n"
        "| A | B |\n"
        "| --- | --- |\n"
        "| 1 | 2 |\n"
        "***\n"
        "Tail paragraph.\n";
    EXPECT_EQ(view.export_text(), expected);

    const auto& decorations = view.line_decorations();
    std::vector<std::string> classes;
    std::map<std::string,
             std::vector<std::tuple<std::size_t, std::size_t, std::string>>>
        spans;
    for (const auto& [id, decoration] : decorations) {
        classes.push_back(decoration.line_class);
        std::vector<std::tuple<std::size_t, std::size_t, std::string>> item;
        for (const TextDecorationSpan& span : decoration.spans) {
            item.emplace_back(span.grapheme_start, span.grapheme_end,
                              span.style_part);
        }
        spans[decoration.line_class] = std::move(item);
        EXPECT_TRUE(view.buffer().find_line(id).has_value());
    }
    std::sort(classes.begin(), classes.end());
    EXPECT_EQ(classes,
              (std::vector<std::string>{"md-heading", "md-paragraph"}));
    ASSERT_EQ(spans.count("md-heading"), 1u);
    ASSERT_EQ(spans.count("md-paragraph"), 1u);
    EXPECT_EQ(spans.at("md-heading"),
              (std::vector<
                  std::tuple<std::size_t, std::size_t, std::string>>{
                  {2, 7, "md-bold"}}));
    EXPECT_EQ(spans.at("md-paragraph"),
              (std::vector<
                  std::tuple<std::size_t, std::size_t, std::string>>{
                  {11, 15, "md-bold"}}));

    const nlohmann::json report = view.inspect().at("markdown_view");
    EXPECT_EQ(report.at("block_count"), 8);
    EXPECT_EQ(report.at("truncated_blocks"), 0);
    EXPECT_EQ(report.at("links"), nlohmann::json::array());
}

// -- shape, schema, linkage, registration ----------------------------------------

TEST(MarkdownView, WidgetShapeSchemaAndIntrospectionMatchTheCatalog) {
    markdown_view view(config("shape"));
    EXPECT_EQ(view.properties().property_names(),
              (std::vector<std::string>{
                  "align", "anchors", "animated_loading", "follow",
                  "highlight_theme", "line_numbers", "max_blocks",
                  "parse_ansi", "selectable", "spinner",
                  "toc", "wrap"}));
    const std::vector<std::string> parts = view.style_parts();
    ASSERT_GE(parts.size(), 12u);
    EXPECT_EQ(std::vector<std::string>(parts.end() - 12, parts.end()),
              (std::vector<std::string>{
                  "line-md-heading", "line-md-paragraph", "line-md-list",
                  "line-md-code_fence", "line-md-block_quote",
                  "line-md-table", "line-md-thematic_break",
                  "line-md-unknown", "span-md-bold", "span-md-italic",
                  "span-md-code", "span-md-link"}));
    EXPECT_EQ(std::set<std::string>(parts.begin(), parts.end()).size(),
              parts.size());

    const nlohmann::json report = view.inspect().at("markdown_view");
    std::set<std::string> keys;
    for (auto it = report.begin(); it != report.end(); ++it) {
        keys.insert(it.key());
    }
    EXPECT_EQ(keys,
              (std::set<std::string>{
                  "max_blocks", "toc", "anchors", "highlight_theme",
                  "block_count", "truncated_blocks", "toc_entries",
                  "toc_truncated", "links", "pending_bytes",
                  "pending_text_bytes", "markup_diagnostics",
                  "render_failures", "worker_active"}));
    EXPECT_EQ(report.at("max_blocks"), 256);
    EXPECT_EQ(report.at("toc"), false);
    EXPECT_EQ(report.at("anchors"), true);
    EXPECT_EQ(report.at("highlight_theme"), "");
    EXPECT_EQ(report.at("block_count"), 0);
    EXPECT_EQ(report.at("truncated_blocks"), 0);
    EXPECT_EQ(report.at("toc_entries"), nlohmann::json::array());
    EXPECT_EQ(report.at("toc_truncated"), 0);
    EXPECT_EQ(report.at("links"), nlohmann::json::array());
    EXPECT_EQ(report.at("pending_bytes"), 0);
    EXPECT_EQ(report.at("pending_text_bytes"), 0);
    EXPECT_EQ(report.at("markup_diagnostics"), nlohmann::json::array());
    EXPECT_EQ(report.at("render_failures"), 0);
    EXPECT_EQ(report.at("worker_active"), false);

    const nlohmann::json& schema =
        builtin_widget_config_schemas().at("markdown-view");
    EXPECT_EQ(schema.at("$id"), "avui.widget/markdown-view.config/v1");
    std::set<std::string> schema_keys;
    for (auto it = schema.at("properties").begin();
         it != schema.at("properties").end(); ++it) {
        schema_keys.insert(it.key());
    }
    EXPECT_EQ(schema_keys,
              (std::set<std::string>{
                  "type", "id", "tags", "classes", "constraints", "style",
                  "theme", "source", "wrap", "max_blocks", "toc", "anchors",
                  "follow", "highlight_theme", "animated_loading",
                  "spinner"}));
    EXPECT_EQ(schema.at("properties").at("max_blocks"),
              (nlohmann::json{{"type", "integer"},
                               {"minimum", 16},
                               {"maximum", 4096},
                               {"default", 256},
                               {"x-avui-binding", "read-write"}}));
    EXPECT_EQ(schema.at("properties").at("anchors"),
              (nlohmann::json{{"type", "boolean"},
                               {"default", true},
                               {"x-avui-binding", "read-write"}}));
    EXPECT_EQ(schema.at("properties").at("follow"),
              (nlohmann::json{{"type", "boolean"},
                               {"default", true},
                               {"x-avui-binding", "read-write"}}));
    EXPECT_EQ(schema.at("properties").at("toc"),
              (nlohmann::json{{"type", "boolean"},
                               {"default", false},
                               {"x-avui-binding", "read-write"}}));
    EXPECT_EQ(schema.at("properties").at("highlight_theme"),
              (nlohmann::json{{"type", "string"},
                               {"default", ""},
                               {"x-avui-binding", "read-write"}}));
    EXPECT_EQ(schema.at("properties").at("wrap"),
              (nlohmann::json{
                  {"enum", nlohmann::json::array({"none", "char", "word"})},
                  {"default", "word"},
                  {"x-avui-binding", "read-write"}}));
    EXPECT_EQ(schema.at("properties").at("source"),
              (nlohmann::json{{"type", "string"}, {"minLength", 1}}));
    EXPECT_EQ(schema.at("required"), (nlohmann::json{"type", "id"}));
}

// The Python twin also proves the module imports without the external
// highlighter packages; C++ has no import step, so this leg scans the
// module sources instead.
TEST(MarkdownViewModule, KeepsHighlighterPackagesAtArmLength) {
    for (const char* name :
         {"include/avui/widgets/markdown_view.hpp", "src/widgets/markdown_view.cpp"}) {
        const std::filesystem::path path =
            std::filesystem::path(AVUI_MARKDOWN_SOURCE_DIR) / name;
        std::ifstream input(path, std::ios::binary);
        ASSERT_TRUE(input.is_open()) << path;
        const std::string source((std::istreambuf_iterator<char>(input)),
                                 std::istreambuf_iterator<char>());
        std::string flat;
        bool previous_space = true;
        for (const char character : source) {
            const bool space =
                std::isspace(static_cast<unsigned char>(character)) != 0;
            if (space) {
                if (!previous_space) {
                    flat += ' ';
                }
                previous_space = true;
            } else {
                flat += character;
                previous_space = false;
            }
        }
        EXPECT_EQ(flat.find("pygments"), std::string::npos) << name;
        EXPECT_EQ(flat.find("tree_sitter"), std::string::npos) << name;
        EXPECT_NE(flat.find("external highlighter packages"),
                 std::string::npos)
            << name;
    }
}

TEST(MarkdownRegistration, MetadataAndFactoryMatchPythonCatalog) {
    WidgetRegistry registry;
    const RegistrationResult result = register_builtin_widgets(registry);
    EXPECT_TRUE(result.ok);
    const WidgetRegistration* entry = registry.lookup("markdown-view");
    ASSERT_NE(entry, nullptr);
    EXPECT_EQ(entry->name, "markdown-view");
    EXPECT_EQ(entry->type_name, "MarkdownView");
    EXPECT_EQ(entry->config_schema, "avui.widget/markdown-view.config/v1");
    EXPECT_EQ(entry->config_schema_document,
              builtin_widget_config_schemas().at("markdown-view"));
    EXPECT_EQ(entry->state_version, 1u);
    EXPECT_EQ(entry->origin, "core");
    EXPECT_TRUE(entry->focusable);
    EXPECT_FALSE(entry->child_container);

    std::unique_ptr<Widget> created =
        registry.create("markdown-view", config("created"));
    markdown_view* widget = dynamic_cast<markdown_view*>(created.get());
    ASSERT_NE(widget, nullptr);
    EXPECT_TRUE(widget->focusable());
    EXPECT_EQ(widget->max_blocks(), 256);
}

} // namespace
} // namespace avui::widgets::test
