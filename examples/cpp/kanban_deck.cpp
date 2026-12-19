// kanban_deck — the C++ twin of examples/python/kanban_deck.py: a
// three-lane board (todo / doing / done) of markup-tagged cards whose two
// cross-lane moves are driven through the semantic command system, compared
// byte-for-byte against the golden fixture the Python twin captured. On
// success the fixture bytes are printed to stdout; on mismatch a diff
// summary goes to stderr and the exit code is nonzero.
#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <iterator>
#include <map>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/core/state.hpp>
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
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/text_view.hpp>

namespace {

using avui::Attr;
using avui::Attrs;
using avui::Style;
using avui::VirtualClock;
using avui::Visibility;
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
using avui::widgets::SplitPane;
using avui::widgets::Stack;
using avui::widgets::StatusBar;
using avui::widgets::TextDecorationSpan;
using avui::widgets::TextLineDecoration;
using avui::widgets::TextView;
using avui::style::TokenTable;
using CommandContext = avui::commands::CommandContext;
using CommandRegistry = avui::commands::CommandRegistry;
using CommandResult = avui::commands::CommandResult;

const std::string kHeader =
    "AVUI kanban deck — three lanes, two command-driven card moves";
const std::string kAddressPrefix =
    "avui://app/avui-kanban-deck/view/main/widget/";
const char* const kThemeName = "nord";
const std::vector<std::string> kLanes = {"todo", "doing", "done"};
constexpr std::size_t kSlotsPerLane = 4;

// Card titles use the bold attribute word; tags use theme token words, so the
// active theme colors them through the parsed spans.
struct Card {
    std::string title_markup;
    std::string tag_markup;
};

const std::map<std::string, Card> kCards = {
    {"fix-login",
     {"[bold]Fix login redirect loop[/]",
      "[accent]bug[/] [error]p1[/] [text]auth[/]"}},
    {"add-tags",
     {"[bold]Add tag filters to board[/]",
      "[text]feature[/] [warning]p2[/]"}},
    {"polish-help",
     {"[bold]Polish help panel copy[/]",
      "[text-muted]docs[/] [info]p3[/]"}},
    {"ship-cli",
     {"[bold]Ship 1.4 CLI notes[/]",
      "[success]release[/] [warning]p2[/]"}},
    {"migrate-db",
     {"[bold]Migrate shard DB[/]",
      "[error]p1[/] [text]infra[/]"}},
    {"seed-fixture",
     {"[bold]Freeze golden fixture[/]",
      "[success]test[/] [info]parity[/]"}},
};

const std::vector<std::pair<std::string, std::vector<std::string>>> kInitialLanes = {
    {"todo", {"fix-login", "add-tags", "polish-help", "ship-cli"}},
    {"doing", {"migrate-db"}},
    {"done", {"seed-fixture"}},
};

const std::vector<std::pair<std::string, std::string>> kMoves = {
    {"fix-login", "doing"},
    {"migrate-db", "done"},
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

// Map one parsed markup span to a TextView style part (the bold title word
// first, then the theme-token color spans).
std::optional<std::string> span_part(const Style& style) {
    if (style.attrs.has(Attr::Bold)) {
        return std::string("card-title");
    }
    if (style.fg.has_value()) {
        return std::string("card-tag");
    }
    return std::nullopt;
}

// Render one card into its slot view: parse the title and tag markup against
// the active tokens, then project the spans as TextView line decorations
// (AVUI-STY-012 consumer idiom: byte-domain spans become grapheme-domain
// decorations over retained line identities).
void project_card(TextView& view, const Card& card,
                   const TokenTable& tokens) {
    const std::array<std::string, 2> markup_lines = {card.title_markup,
                                                    card.tag_markup};
    const std::array<std::string, 2> line_classes = {"card-title-line",
                                                     "card-tags-line"};
    std::vector<std::string> texts;
    std::vector<std::vector<TextDecorationSpan>> span_sets;
    for (const std::string& markup : markup_lines) {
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
            view.buffer().line(index).id, line_classes[index],
            std::move(span_sets[index])});
    }
    std::string error;
    if (!view.set_line_decorations(std::move(decorations), &error)) {
        throw std::runtime_error(
            "kanban deck card decorations were rejected: " + error);
    }
}

std::string count_footer(std::size_t count) {
    return count == 1 ? "1 card" : std::to_string(count) + " cards";
}

struct LaneHandles {
    Frame* frame = nullptr;
    std::vector<Frame*> slot_frames;
    std::vector<TextView*> slots;
};

// One titled lane frame with a fixed pool of card slot mini-panels.
LaneHandles compose_lane(const std::string& name, SplitPane& workspace) {
    LaneHandles lane;
    auto frame = std::make_unique<Frame>(widget_config("lane-" + name));
    frame->set_title(name);
    frame->set_padding(1);
    lane.frame = frame.get();

    auto cards =
        std::make_unique<Stack>(widget_config("lane-" + name + "-cards"),
                                Axis::Vertical);
    cards->set_gap(1);
    cards->set_tracks(
        std::vector<Length>(kSlotsPerLane, Length::cells(4)));
    for (std::size_t index = 0; index < kSlotsPerLane; ++index) {
        const std::string suffix =
            name + "-card-" + std::to_string(index);
        auto slot = std::make_unique<Frame>(widget_config("lane-" + suffix));
        slot->set_padding(0);
        auto view = std::make_unique<TextView>(
            widget_config("lane-" + suffix + "-view"));
        lane.slots.push_back(view.get());
        slot->add_child(std::move(view));
        lane.slot_frames.push_back(slot.get());
        cards->add_child(std::move(slot));
    }
    frame->add_child(std::move(cards));
    workspace.add_child(std::move(frame));
    return lane;
}

struct Scene {
    std::unique_ptr<Widget> root;
    std::map<std::string, LaneHandles> lanes;
    StatusBar* status = nullptr;
};

Scene compose_scene() {
    auto root = std::make_unique<Dock>(widget_config("root"));
    auto title = std::make_unique<Label>(widget_config("title"));
    title->set_text("AVUI kanban deck — three lanes, two command moves");
    title->set_align(LabelAlign::Center);

    auto workspace =
        std::make_unique<SplitPane>(widget_config("lanes"), Axis::Horizontal);
    workspace->set_weights({1, 1, 1});
    Scene scene;
    for (const std::string& name : kLanes) {
        scene.lanes.emplace(name, compose_lane(name, *workspace));
    }

    auto status = std::make_unique<StatusBar>(widget_config("status"));
    scene.status = status.get();

    root->set_edges({DockEdge::Top, DockEdge::Fill, DockEdge::Bottom});
    root->set_extents(
        {Length::cells(1), Length::fill(), Length::cells(1)});
    root->add_child(std::move(title));
    root->add_child(std::move(workspace));
    root->add_child(std::move(status));

    scene.root = std::move(root);
    return scene;
}

// Lane state plus its widget projection, moved only through commands.
class Board {
public:
    Board(const TokenTable* tokens, std::map<std::string, LaneHandles> lanes,
         StatusBar* status)
        : tokens_(*tokens), lanes_(std::move(lanes)), status_(status) {
        for (const auto& [name, ids] : kInitialLanes) {
            cards_[name] = ids;
        }
    }

    void project() {
        for (const std::string& name : kLanes) {
            LaneHandles& lane = lanes_.at(name);
            const std::vector<std::string>& ids = cards_.at(name);
            for (std::size_t index = 0; index < kSlotsPerLane; ++index) {
                Frame* slot = lane.slot_frames[index];
                if (index < ids.size()) {
                    project_card(*lane.slots[index], kCards.at(ids[index]),
                                 tokens_);
                    slot->set_visibility(Visibility::VISIBLE);
                } else {
                    slot->set_visibility(Visibility::COLLAPSED);
                }
            }
            lane.frame->set_footer(count_footer(ids.size()));
        }
        std::string totals;
        for (const std::string& name : kLanes) {
            if (!totals.empty()) {
                totals += ' ';
            }
            totals += name + "=" + std::to_string(cards_.at(name).size());
        }
        status_->set_fields(nlohmann::json::array({
            nlohmann::json{{"id", "board"},
                            {"text", "kanban deck"},
                            {"width", "auto"}},
            nlohmann::json{{"id", "totals"},
                            {"text", totals},
                            {"width", "flex"}},
            nlohmann::json{{"id", "moves"},
                            {"text", "moves=" + std::to_string(moves_)},
                            {"width", "auto"},
                            {"align", "right"}},
        }));
    }

    // Move one card to a lane; return the lane it moved from.
    std::string move(const std::string& card_id, const std::string& to_lane) {
        if (kCards.find(card_id) == kCards.end()) {
            throw std::runtime_error("unknown card '" + card_id + "'");
        }
        if (lanes_.find(to_lane) == lanes_.end()) {
            throw std::runtime_error("unknown lane '" + to_lane + "'");
        }
        std::string source;
        bool found = false;
        for (const std::string& name : kLanes) {
            const std::vector<std::string>& lane = cards_.at(name);
            if (std::find(lane.begin(), lane.end(), card_id) != lane.end()) {
                source = name;
                found = true;
                break;
            }
        }
        if (!found) {
            throw std::runtime_error("card '" + card_id +
                                    "' is not on the board");
        }
        if (source == to_lane) {
            throw std::runtime_error("card '" + card_id + "' is already in " +
                                    to_lane);
        }
        std::vector<std::string>& from_lane = cards_.at(source);
        from_lane.erase(std::find(from_lane.begin(), from_lane.end(), card_id));
        cards_.at(to_lane).push_back(card_id);
        moves_ += 1;
        project();
        return source;
    }

private:
    const TokenTable& tokens_;
    std::map<std::string, LaneHandles> lanes_;
    StatusBar* status_ = nullptr;
    std::map<std::string, std::vector<std::string>> cards_;
    int moves_ = 0;
};

void register_move_command(CommandRegistry& commands, Board& board) {
    commands.register_command(
        "board.move_card", "Move a card between lanes",
        std::vector<avui::commands::ArgField>{
            {"card", avui::commands::ArgKind::String, true, false},
            {"to_lane", avui::commands::ArgKind::String, true, false}});

    commands.add_handler(
        "board.move_card", avui::commands::HandlerTier::Application, "",
        nullptr,
        [&board](const CommandContext& context) -> CommandResult {
            const std::string card_id =
                context.args["card"].get<std::string>();
            const std::string to_lane =
                context.args["to_lane"].get<std::string>();
            try {
                const std::string source = board.move(card_id, to_lane);
                return CommandResult::completed(nlohmann::json{
                    {"card", card_id}, {"from", source}, {"to", to_lane}});
            } catch (const std::exception& error) {
                return CommandResult::failed(error.what());
            }
        });
}

std::string confirmation(const CommandResult& result) {
    return "move ok card=" + result.value["card"].get<std::string>() +
           " lane=" + result.value["from"].get<std::string>() + "->" +
           result.value["to"].get<std::string>();
}

std::string render_deck() {
    VirtualClock clock;
    avui::backend::HeadlessBackend backend{
        avui::backend::HeadlessBackend::Config{{120, 30}}};
    backend.initialize();
    avui::Application app{"avui-kanban-deck", clock};
    avui::render::FramePipeline pipeline{backend, clock};
    LayoutEngine layout{LayoutEngine::Config{4, std::nullopt}};
    avui::tags::TagIndex tag_index;
    avui::style::StyleEngine styles{
        avui::style::load_builtin_theme(kThemeName),
        backend.capabilities()};
    EventEmitter emitter{[&] { return app.next_sequence(); }, clock,
                         "avui-kanban-deck"};
    CommandRegistry commands{emitter};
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
    config.commands = &commands;
    config.parent_scope = &app.root_scope();
    config.address_prefix = kAddressPrefix;
    WidgetTree tree{std::move(config)};
    pipeline.set_sequence_source([&] { return app.next_sequence(); });
    pipeline.set_style_engine(&styles);
    router.set_focus_manager(&focus);

    Scene scene = compose_scene();
    Board board{&styles.tokens(), std::move(scene.lanes), scene.status};
    register_move_command(commands, board);
    Widget& root_ref = tree.mount_root(std::move(scene.root));
    pipeline.set_layout_root(&root_ref, &layout);
    board.project();
    app.drain(4096);

    std::vector<std::string> blocks;
    const auto commit = [&](const std::string& label) {
        const std::optional<avui::render::FrameMetrics> metrics =
            pipeline.render_frame();
        if (!metrics.has_value() || !metrics->commit_succeeded) {
            throw std::runtime_error(
                "kanban deck frame did not commit (" + label + ")");
        }
        blocks.push_back("=== board: " + label + " ===\n" +
                        backend.plain_text());
    };

    commit("before");
    for (std::size_t index = 0; index < kMoves.size(); ++index) {
        CommandContext context;
        context.view_id = "main";
        context.scope_id = "board";
        const CommandResult result = commands.invoke(
            "board.move_card",
            nlohmann::json{{"card", kMoves[index].first},
                             {"to_lane", kMoves[index].second}},
            context);
        if (result.status != avui::commands::CommandStatus::Completed) {
            throw std::runtime_error("move command failed: " + result.error);
        }
        blocks.push_back(confirmation(result));
        app.drain(4096);
        clock.advance_ms(1000);
        commit("after move #" + std::to_string(index + 1));
    }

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

} // namespace

std::optional<std::string> read_fixture() {
    const std::string path =
        std::string(AVUI_EXAMPLES_FIXTURES_DIR) + "/kanban-deck-frame.txt";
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
    std::cerr << "kanban deck output differs from fixture: "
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

int main() {
    std::string actual;
    try {
        actual = render_deck();
    } catch (const std::exception& error) {
        std::cerr << "kanban deck failed: " << error.what() << "\n";
        return 1;
    }
    const std::optional<std::string> fixture = read_fixture();
    if (!fixture.has_value()) {
        std::cerr << "kanban deck fixture is missing or empty under "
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
