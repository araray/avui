// harness_theater — the C++ twin of examples/python/harness_theater.py:
// the FIRST example built on the AVUI testing harness itself. The same
// composed stage (title Label, script TextView, counting Label, echo
// TextInput, StatusBar) is driven through avui::testing::HeadlessHarness —
// mount, key/text injection along the real backend event path, a
// capture-phase router handler counting key presses, settle-until-quiet —
// and every harness verb gets the same printed verdict or frame the Python
// twin emits. The scenario runs twice on fresh harnesses; the replay's
// blocks and final frame are asserted against the first run (the in-program
// golden: record once, assert the replay), and the assembled stdout is
// compared byte-for-byte against the golden fixture
// examples/fixtures/harness-theater-frame.txt the Python twin captured.
// On success the fixture bytes are printed to stdout; on mismatch a diff
// summary goes to stderr and the exit code is nonzero.
#include <algorithm>
#include <cstddef>
#include <deque>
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

#include <avui/core/geometry.hpp>
#include <avui/events/router.hpp>
#include <avui/layout/engine.hpp>
#include <avui/render/display_list.hpp>
#include <avui/runtime/event.hpp>
#include <avui/testing/testing.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/text_input.hpp>
#include <avui/widgets/text_view.hpp>

namespace {

using avui::DisplayList;
using avui::Event;
using avui::Size;
using avui::Widget;
using avui::WidgetConfig;
using avui::events::EventContext;
using avui::layout::Axis;
using avui::layout::DockEdge;
using avui::layout::Length;
using avui::widgets::Dock;
using avui::widgets::Frame;
using avui::widgets::Label;
using avui::widgets::LabelAlign;
using avui::widgets::Stack;
using avui::widgets::StatusBar;
using avui::widgets::TextInput;
using avui::widgets::TextView;

const std::string kAppId = "avui-harness-theater";
const std::string kHeader =
    "AVUI harness theater — the test harness demonstrated on itself";
const std::string kTitleText =
    "AVUI harness theater — mount · inject · settle · observe";
const Size kScreen{120, 30};

const std::string kScriptText =
    "the scenario the harness plays on this stage\n"
    "  1. mount the scene, settle, first frame commits\n"
    "  2. inject key x, inject text hi\n"
    "  3. inject Backspace, settle until quiet\n"
    "  4. observe the widgets, assert the golden frame";

WidgetConfig widget_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    return config;
}

struct Scene {
    std::unique_ptr<Widget> root;
    TextView* script_view = nullptr;
    Label* counter = nullptr;
    TextInput* echo = nullptr;
    StatusBar* status = nullptr;
};

Scene compose_scene() {
    auto root = std::make_unique<Dock>(widget_config("root"));
    auto title = std::make_unique<Label>(widget_config("title"));
    title->set_text(kTitleText);
    title->set_align(LabelAlign::Center);

    auto script_view = std::make_unique<TextView>(widget_config("script-view"));
    TextView* script_ptr = script_view.get();
    script_view->set_text(kScriptText);
    script_view->set_focusable(false);

    auto counter = std::make_unique<Label>(widget_config("counter"));
    Label* counter_ptr = counter.get();
    counter->set_text("counted 0");

    auto echo = std::make_unique<TextInput>(widget_config("keyecho"));
    TextInput* echo_ptr = echo.get();
    echo->set_placeholder("keys land here when the harness injects");

    auto stage_body =
        std::make_unique<Stack>(widget_config("stage-body"), Axis::Vertical);
    stage_body->set_tracks(
        {Length::fill(), Length::cells(1), Length::cells(1)});
    stage_body->add_child(std::move(script_view));
    stage_body->add_child(std::move(counter));
    stage_body->add_child(std::move(echo));

    auto stage = std::make_unique<Frame>(widget_config("stage"));
    stage->set_title("Stage — the harness drives the scene");
    stage->set_footer("capture-phase key counter · focused echo input");
    stage->set_padding(1);
    stage->add_child(std::move(stage_body));

    auto status = std::make_unique<StatusBar>(widget_config("status"));
    StatusBar* status_ptr = status.get();
    status->set_fields(nlohmann::json::array({
        nlohmann::json{{"id", "app"},
                        {"text", "harness theater"},
                        {"width", "auto"}},
        nlohmann::json{{"id", "phase"},
                        {"text", "mounted"},
                        {"width", "flex"}},
        nlohmann::json{{"id", "clock"},
                        {"text", "virtual clock"},
                        {"width", "auto"},
                        {"align", "right"}},
    }));

    root->set_edges({DockEdge::Top, DockEdge::Fill, DockEdge::Bottom});
    root->set_extents(
        {Length::cells(1), Length::fill(), Length::cells(1)});
    root->add_child(std::move(title));
    root->add_child(std::move(stage));
    root->add_child(std::move(status));

    Scene scene;
    scene.root = std::move(root);
    scene.script_view = script_ptr;
    scene.counter = counter_ptr;
    scene.echo = echo_ptr;
    scene.status = status_ptr;
    return scene;
}

// The Python twin's EventTap verdict, mirrored through the harness journal:
// the injected input events routed after `mark`, in order, filtered to the
// two injected types (the journal also fans in command events).
std::string tap_line(const std::deque<Event>& journal, std::size_t mark) {
    std::string types;
    for (std::size_t index = mark; index < journal.size(); ++index) {
        const std::string& type = journal[index].type;
        if (type != "input.key.pressed" && type != "input.text") {
            continue;
        }
        if (!types.empty()) {
            types += ',';
        }
        types += type;
    }
    return "observe ok tap=" + types;
}

struct ScenarioRun {
    std::vector<std::string> blocks;
    DisplayList snapshot;
    std::string plain_text;
};

// Play the harness scenario once on a fresh harness.
ScenarioRun run_scenario() {
    Scene scene = compose_scene();

    avui::testing::HeadlessHarness::Config config;
    config.id = kAppId;
    config.size = kScreen;
    avui::testing::HeadlessHarness harness(std::move(scene.root), config);

    std::vector<std::string> blocks;
    auto block = [&blocks, &harness](const std::string& label,
                                   std::vector<std::string> verdicts) {
        std::string text =
            "=== harness: " + label + " ===\n" + harness.plain_text();
        for (const std::string& verdict : verdicts) {
            text += '\n';
            text += verdict;
        }
        blocks.push_back(std::move(text));
    };

    harness.start();

    int count = 0;
    harness.router().add_handler(
        harness.root(), "input.key.pressed",
        [&count, &scene](EventContext&) {
            ++count;
            scene.counter->set_text("counted " + std::to_string(count));
        },
        /*capture=*/true);

    // --- mount + settle ----------------------------------------------
    harness.settle();
    if (harness.focus().focused() != scene.echo) {
        throw std::runtime_error(
            "harness theater echo input was not auto-focused");
    }
    block("mounted",
          {R"(observe ok widget=counter text="counted 0")",
           "observe ok widget=keyecho focus=focused"});

    // --- input injection + settle-until-quiet --------------------------
    const std::size_t tap_mark = harness.journal().size();
    harness.inject_key("x");
    harness.inject_text("hi");
    scene.status->set_field_text("phase", "injected key");
    harness.settle();
    block("injected key",
          {R"(observe ok widget=counter text="counted 1")",
           R"(observe ok widget=keyecho text="hi")",
           tap_line(harness.journal(), tap_mark)});

    harness.inject_key("Backspace");
    scene.status->set_field_text("phase", "quiet");
    harness.settle();
    harness.settle();
    if (harness.backend().pending_events() != 0) {
        throw std::runtime_error("harness theater never settled to quiet");
    }
    block("settled",
          {R"(observe ok widget=counter text="counted 2")",
           R"(observe ok widget=keyecho text="h")",
           tap_line(harness.journal(), tap_mark),
           "observe ok settle=quiet"});

    ScenarioRun run;
    run.blocks = std::move(blocks);
    run.snapshot = harness.snapshot();
    run.plain_text = harness.plain_text();
    harness.stop(0);
    return run;
}

std::optional<std::string> read_fixture() {
    const std::string path =
        std::string(AVUI_EXAMPLES_FIXTURES_DIR) +
        "/harness-theater-frame.txt";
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
    std::cerr << "harness theater output differs from fixture: "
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

std::string assemble_output(const ScenarioRun& first) {
    std::string output = kHeader + "\n\n";
    for (std::size_t index = 0; index < first.blocks.size(); ++index) {
        if (index > 0) {
            output += "\n\n";
        }
        output += first.blocks[index];
    }
    output += '\n';
    output += "golden ok frame=" +
              std::to_string(first.snapshot.size.width) + "x" +
              std::to_string(first.snapshot.size.height);
    output += '\n';
    return output;
}

} // namespace

int main() {
    std::string actual;
    try {
        const ScenarioRun first = run_scenario();
        const ScenarioRun replay = run_scenario();
        if (replay.blocks != first.blocks) {
            throw std::runtime_error(
                "harness theater replay printed different bytes than run one");
        }
        avui::testing::assert_plain_text(replay.plain_text,
                                         first.plain_text);
        avui::testing::assert_display_list(
            replay.snapshot, first.snapshot.serialize(),
            /*ignore_sequence=*/true);
        actual = assemble_output(first);
    } catch (const std::exception& error) {
        std::cerr << "harness theater failed: " << error.what() << "\n";
        return 1;
    }
    const std::optional<std::string> fixture = read_fixture();
    if (!fixture.has_value()) {
        std::cerr << "harness theater fixture is missing or empty under "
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
