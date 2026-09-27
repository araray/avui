// Admin console — B07-R2 reference application, C++ realization
// (Table 16.14 row 3).
//
// Scenario families (Table 16.6, cited by Table 16.14): AC-INPUT (focus
// scopes, keyboard activation, modal trapping, emergency bindings — AC-05
// fixtures) and AC-CONFIG (typed validation diagnostics with codes — AC-06
// fixtures). Mirrors admin_console.py: TextInput fields, a Checkbox, a
// RadioGroup, a Button, a modal Dialog confirmation, typed semantic
// commands, a layered keymap, and explicit focus scopes.
//
// Visible states: empty, loading (virtual-clock probe), stale (non-color
// marker past the freshness deadline), degraded (failed probe command),
// error (port outside its typed domain), and too-small (below the 20x5
// minimum; quit stays routed — AVUI-LAY-007 posture at application level).
//
// Deterministic: virtual clock, no wall time, no terminal acquisition.
// Prints every phase frame then one canonical JSON summary. Exit codes:
// 0 success, 1 scenario failure.
//
// Build against the installed AVUI C++ package (see this directory's
// CMakeLists.txt):
//   cmake -S examples/reference/admin_console -B build-admin-console \
//         -DCMAKE_PREFIX_PATH=<installed-avui-prefix>
//   cmake --build build-admin-console
//   ./build-admin-console/admin_console

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/commands/keymap.hpp>
#include <avui/core/error.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/input/keys.hpp>
#include <avui/layout/containers.hpp>
#include <avui/layout/fallback.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/form_controls.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/text_input.hpp>

namespace {

constexpr const char* kAppId = "admin-console";
constexpr const char* kAddressPrefix =
    "avui://app/admin-console/view/main/widget/";
const avui::Size kViewport{80, 24};
constexpr std::int64_t kStalenessMs = 30'000;
constexpr std::size_t kJournalBound = 8;

avui::WidgetConfig config(std::string id, bool focusable = false) {
    avui::WidgetConfig value;
    value.id = std::move(id);
    value.focusable = focusable;
    return value;
}

struct Diagnostic {
    std::string code;
    std::string field;
    std::string message;
};

std::vector<Diagnostic> validate_form(const std::string& host,
                                      const std::string& port) {
    std::vector<Diagnostic> findings;
    if (host.empty()) {
        findings.push_back(
            {"admin.host_missing", "host", "host must not be empty"});
    } else if (host.size() > 64) {
        findings.push_back(
            {"admin.host_too_long", "host", "host exceeds 64 bytes"});
    }
    const bool digits =
        !port.empty() && std::all_of(port.begin(), port.end(), [](char c) {
            return c >= '0' && c <= '9';
        });
    if (port.empty()) {
        findings.push_back(
            {"admin.port_missing", "port", "port must not be empty"});
    } else if (!digits) {
        findings.push_back({"admin.port_range", "port",
                            "port must be an integer in [1,65535]"});
    } else {
        const long value = std::stol(port);
        if (value < 1 || value > 65535) {
            findings.push_back({"admin.port_range", "port",
                                "port must be an integer in [1,65535]"});
        }
    }
    return findings;
}

class Console {
  public:
    Console()
        : application_(kAppId, clock_),
          emitter_([this] { return application_.next_sequence(); }, clock_,
                   kAppId),
          commands_(emitter_), focus_(emitter_), router_(emitter_, commands_) {
        router_.set_focus_manager(&focus_);
        router_.set_view_id_provider([] { return std::string("main"); });

        auto root = std::make_unique<avui::widgets::Stack>(config("root"));
        root_ = root.get();

        root->add_child(make_label("title", "Operator admin console"));

        auto host = std::make_unique<avui::widgets::TextInput>(
            config("host", true));
        host_ = host.get();
        host_->set_placeholder("db-primary.internal");
        root->add_child(field_row("Host ", std::move(host)));

        auto port = std::make_unique<avui::widgets::TextInput>(
            config("port", true));
        port_ = port.get();
        port_->set_placeholder("8443");
        root->add_child(field_row("Port ", std::move(port)));

        auto verbosity =
            std::make_unique<avui::widgets::RadioGroup>(config("verbosity",
                                                               true));
        verbosity_ = verbosity.get();
        verbosity_->set_label("Verbosity");
        verbosity_->set_options({{"quiet", "Quiet", false},
                                 {"normal", "Normal", false},
                                 {"verbose", "Verbose", false}});
        root->add_child(std::move(verbosity));

        auto autorefresh = std::make_unique<avui::widgets::Checkbox>(
            config("autorefresh", true));
        autorefresh_ = autorefresh.get();
        autorefresh_->set_label("Auto-refresh settings");
        root->add_child(std::move(autorefresh));

        auto save =
            std::make_unique<avui::widgets::Button>(config("save", true));
        save_ = save.get();
        save_->set_text("Save [Ctrl+S]");
        save_->set_command("admin.save");
        root->add_child(std::move(save));

        root->add_child(make_label("status-heading", "Status"));
        auto status_pair = make_label_owned("status", "no settings loaded");
        status_ = status_pair.first;
        root->add_child(std::move(status_pair.second));
        root->add_child(make_label("validation-heading", "Validation"));
        auto findings_pair = make_label_owned("findings", "-");
        findings_ = findings_pair.first;
        root->add_child(std::move(findings_pair.second));

        auto dialog = std::make_unique<avui::widgets::Dialog>(config("confirm"));
        dialog_ = dialog.get();
        dialog_->set_title("Apply settings");
        dialog_->set_body("Apply the validated settings to production?");
        nlohmann::json actions = nlohmann::json::array(
            {nlohmann::json{{"label", "Cancel"}, {"role", "cancel"}},
             nlohmann::json{{"label", "Apply"}, {"role", "default"}}});
        dialog_->set_actions(std::move(actions));
        dialog_->set_close_callback(
            [this](const avui::widgets::DialogCloseResult& result) {
                dialog_closed(result);
            });
        root->add_child(std::move(dialog));

        root->set_tracks({avui::layout::Length::cells(1),
                          avui::layout::Length::cells(1),
                          avui::layout::Length::cells(1),
                          avui::layout::Length::cells(4),
                          avui::layout::Length::cells(1),
                          avui::layout::Length::cells(1),
                          avui::layout::Length::cells(1),
                          avui::layout::Length::cells(1),
                          avui::layout::Length::cells(1),
                          avui::layout::Length::cells(2),
                          avui::layout::Length::auto_()});

        avui::WidgetTree::Config tree_config;
        tree_config.queue = &application_.queue();
        tree_config.scheduler = &application_.scheduler();
        tree_config.commands = &commands_;
        tree_config.router = &router_;
        tree_config.focus = &focus_;
        tree_config.emitter = &emitter_;
        tree_config.address_prefix = kAddressPrefix;
        tree_ = std::make_unique<avui::WidgetTree>(std::move(tree_config));

        register_commands();
        bind_keys();
        tree_->mount_root(std::move(root));
        application_.drain(4096);
        avui::focus::ScopeConfig scope;
        scope.id = "form";
        scope.root = root_;
        scope.default_target = host_;
        focus_.push_scope(std::move(scope), "startup-view");
        focus_.request_focus(*host_, "startup");
        application_.drain(4096);
        refresh();
    }

    nlohmann::json run_scenario() {
        nlohmann::json frames = nlohmann::json::object();
        std::vector<std::pair<std::string, std::vector<std::string>>>
            frame_order;
        const auto capture = [&frames, &frame_order](
                                 const std::string& name,
                                 std::vector<std::string> rows) {
            frames[name] = rows;
            frame_order.emplace_back(name, std::move(rows));
        };
        capture("empty", render(kViewport));

        application_.scheduler().call_later(100, [this] { settings_loaded(); });
        state_.phase = "loading";
        refresh();
        capture("loading", render(kViewport));
        clock_.advance_ms(100);
        application_.drain(4096);
        refresh();

        focus_.request_focus(*host_, "scenario");
        type_text("db-primary.internal");
        application_.drain(4096);

        focus_.request_focus(*port_, "scenario");
        type_text("70000");
        application_.drain(4096);
        state_.diagnostics = validate_form(host_->value(), port_->value());
        refresh();
        capture("error", render(kViewport));

        for (int i = 0; i < 5; ++i) {
            key("Backspace");
        }
        type_text("8443");
        application_.drain(4096);
        focus_.request_focus(*verbosity_, "scenario");
        key("Down");
        key("Space");
        application_.drain(4096);
        focus_.request_focus(*autorefresh_, "scenario");
        key("Space");
        application_.drain(4096);
        state_.diagnostics = validate_form(host_->value(), port_->value());
        refresh();
        capture("valid", render(kViewport));

        commands_.invoke("admin.probe", nullptr,
                         avui::commands::CommandContext{});
        clock_.advance_ms(kStalenessMs + 1);
        refresh();
        capture("degraded-stale", render(kViewport));

        key("Ctrl+S");
        application_.drain(4096);
        const avui::events::Node* modal_target = focus_.focused();
        const auto dialog_trap = focus_.trap_state();
        capture("dialog", render(kViewport));
        key("Tab");
        application_.drain(4096);
        const avui::events::Node* trapped = focus_.focused();
        const auto still_trapped = focus_.trap_state();
        const bool trapped_inside = within_dialog(trapped);
        key("Shift+Tab");
        application_.drain(4096);
        key("Enter");
        application_.drain(4096);
        capture("saved", render(kViewport));

        const avui::Size tiny{12, 4};
        capture("too-small", render(tiny));

        key("F10");
        application_.drain(4096);
        const int focused_quits = quit_invocations_;
        while (focus_.scope_depth() > 0) {
            focus_.pop_scope("scenario complete");
        }
        std::vector<avui::Event> quit_events;
        router_.set_journal(
            [&quit_events](const avui::Event& event) {
                quit_events.push_back(event);
            });
        key("F10");
        application_.drain(4096);

        for (const auto& [name, rows] : frame_order) {
            std::printf("--- %s ---\n", name.c_str());
            for (const std::string& row : rows) {
                std::printf("%s\n", row.c_str());
            }
        }

        nlohmann::json summary = nlohmann::json::object();
        summary["application"] = kAppId;
        summary["command_journal"] = state_.journal;
        summary["dialog_applied"] = state_.saved;
        summary["dialog_painted"] =
            frame_contains(frames["dialog"], "Apply settings");
        summary["dialog_was_modal"] =
            dialog_trap == avui::focus::TrapState::TRAPPED &&
            still_trapped == avui::focus::TrapState::TRAPPED &&
            modal_target != nullptr && trapped != nullptr && trapped_inside;
        summary["diagnostics"] = nlohmann::json::array();
        for (const Diagnostic& item : state_.diagnostics) {
            summary["diagnostics"].push_back(
                {{"code", item.code},
                 {"field", item.field},
                 {"message", item.message}});
        }
        summary["emergency_focused"] = focused_quits == 1;
        summary["emergency_unfocused"] = std::any_of(
            quit_events.begin(), quit_events.end(),
            [](const avui::Event& event) {
                return event.handled && event.payload.value("key", "") == "F10";
            });
        summary["frames"] = frames;
        summary["host_value"] = host_->value();
        summary["port_value"] = port_->value();
        summary["probe"] = state_.probe;
        summary["verbosity"] = verbosity_->value();
        return summary;
    }

    void close() {
        if (dialog_->is_open()) {
            avui::commands::CommandContext context;
            context.target = dialog_;
            commands_.invoke("dialog.cancel", nullptr, context);
            application_.drain(4096);
        }
        while (focus_.scope_depth() > 0) {
            focus_.pop_scope("console close");
        }
        tree_->shutdown_unmount_all();
        tree_.reset();
        application_.run_shutdown("example complete");
    }

  private:
    struct ConsoleState {
        std::string phase = "empty";
        std::int64_t loaded_at_ms = -1;
        std::vector<Diagnostic> diagnostics;
        bool saved = false;
        std::string probe = "not-run";
        std::vector<std::string> journal;

        void note(const std::string& entry) {
            if (journal.size() >= kJournalBound) {
                journal.erase(journal.begin());
            }
            journal.push_back(entry);
        }
    };

    std::unique_ptr<avui::widgets::Label> make_label(
        const std::string& id, const std::string& text) {
        auto label = std::make_unique<avui::widgets::Label>(config(id));
        label->set_text(text);
        return label;
    }

    std::pair<avui::widgets::Label*,
              std::unique_ptr<avui::widgets::Label>>
    make_label_owned(const std::string& id, const std::string& text) {
        auto label = make_label(id, text);
        avui::widgets::Label* raw = label.get();
        return {raw, std::move(label)};
    }

    std::unique_ptr<avui::widgets::Stack> field_row(
        const std::string& caption, std::unique_ptr<avui::Widget> field) {
        auto row = std::make_unique<avui::widgets::Stack>(
            config(caption + "-row"), avui::layout::Axis::Horizontal);
        row->add_child(make_label(caption + "-caption", caption));
        row->add_child(std::move(field));
        row->set_tracks(
            {avui::layout::Length::cells(
                 static_cast<std::uint32_t>(caption.size())),
             avui::layout::Length::fill()});
        return row;
    }

    void register_commands() {
        commands_.register_command("admin.save", "Validate and apply the form");
        commands_.add_handler(
            "admin.save", avui::commands::HandlerTier::Application, "",
            nullptr,
            [this](const avui::commands::CommandContext&) {
                return save_handler();
            });
        commands_.register_command("admin.reset", "Reset every field");
        commands_.add_handler(
            "admin.reset", avui::commands::HandlerTier::Application, "",
            nullptr,
            [this](const avui::commands::CommandContext&) {
                return reset_handler();
            });
        commands_.register_command("admin.probe", "Probe the settings source");
        commands_.add_handler(
            "admin.probe", avui::commands::HandlerTier::Application, "",
            nullptr,
            [this](const avui::commands::CommandContext&) {
                return probe_handler();
            });
        // The framework emergency binding routes F10 here (layer 0); an
        // observable handler proves the routing end to end.
        commands_.register_command("app.quit", "Quit the console");
        commands_.add_handler(
            "app.quit", avui::commands::HandlerTier::Application, "",
            nullptr,
            [this](const avui::commands::CommandContext&) {
                ++quit_invocations_;
                state_.note("app.quit via emergency binding");
                return avui::commands::CommandResult::completed();
            });
    }

    void bind_keys() {
        const std::vector<std::pair<std::string, std::string>> bindings = {
            {"Ctrl+S", "admin.save"},
            {"Ctrl+R", "admin.reset"},
            {"F3", "admin.probe"},
        };
        for (const auto& [spelling, command] : bindings) {
            avui::commands::KeyBinding binding(
                avui::commands::KeymapLayer::Application,
                avui::input::parse_key_chord(spelling), "", command, nullptr,
                nullptr, "examples/reference/admin_console:" + command);
            router_.keymap().add_binding(std::move(binding));
        }
    }

    avui::commands::CommandResult save_handler() {
        state_.diagnostics = validate_form(host_->value(), port_->value());
        if (!state_.diagnostics.empty()) {
            state_.note("admin.save rejected (validation)");
            refresh();
            return avui::commands::CommandResult::failed("validation failed");
        }
        if (!dialog_->open("admin-save")) {
            return avui::commands::CommandResult::failed("dialog unavailable");
        }
        state_.note("admin.save confirmation opened");
        refresh();
        return avui::commands::CommandResult::completed();
    }

    avui::commands::CommandResult reset_handler() {
        host_->set_value("");
        port_->set_value("");
        autorefresh_->set_checked(false);
        state_.phase = "empty";
        state_.saved = false;
        state_.diagnostics.clear();
        state_.note("admin.reset");
        refresh();
        return avui::commands::CommandResult::completed();
    }

    avui::commands::CommandResult probe_handler() {
        state_.probe = "degraded";
        state_.note("admin.probe failed");
        refresh();
        return avui::commands::CommandResult::failed(
            "settings source unreachable");
    }

    void dialog_closed(const avui::widgets::DialogCloseResult& result) {
        if (result.role == "default") {
            state_.saved = true;
            state_.phase = "saved";
            state_.note("dialog apply");
        } else {
            state_.note("dialog " +
                        (result.role.empty() ? "closed" : result.role));
        }
        refresh();
    }

    void settings_loaded() {
        state_.phase = "loaded";
        state_.loaded_at_ms = clock_.now_ms();
        state_.probe = "ok";
        refresh();
    }

    std::string status_text() const {
        if (state_.phase == "empty") {
            return "no settings loaded";
        }
        if (state_.probe == "degraded") {
            return "! degraded: settings source unreachable";
        }
        if (state_.loaded_at_ms < 0) {
            return "loading...";
        }
        const std::int64_t age = clock_.now_ms() - state_.loaded_at_ms;
        if (age > kStalenessMs) {
            return "\u2205 stale: settings loaded " +
                   std::to_string(age / 1000) + "s ago";
        }
        if (state_.saved) {
            return "saved (loaded " + std::to_string(age / 1000) + "s ago)";
        }
        if (age >= 100) {
            return "loaded";
        }
        return "loading... " + std::to_string(age) + "ms elapsed";
    }

    void refresh() {
        status_->set_text(status_text());
        if (!state_.diagnostics.empty()) {
            std::string joined;
            for (const Diagnostic& item : state_.diagnostics) {
                if (!joined.empty()) {
                    joined += "; ";
                }
                joined += item.code + ": " + item.message;
            }
            findings_->set_text(joined);
        } else {
            findings_->set_text("-");
        }
    }

    void arrange(avui::Size viewport) {
        avui::layout::LayoutContext context;
        for (const auto& root : tree_->roots()) {
            root->measure(context, viewport);
            root->arrange(context, avui::Rect{avui::Point{0, 0}, viewport});
        }
    }

    static bool frame_contains(const std::vector<std::string>& rows,
                               const std::string& needle) {
        return std::any_of(rows.begin(), rows.end(),
                           [&needle](const std::string& row) {
                               return row.find(needle) != std::string::npos;
                           });
    }

    std::vector<std::string> render(avui::Size viewport) {
        if (viewport.width < avui::layout::kDefaultMinSize.width ||
            viewport.height < avui::layout::kDefaultMinSize.height) {
            const std::string message(avui::layout::kTooSmallMessage);
            const auto padding =
                (viewport.width -
                 static_cast<std::int32_t>(message.size())) /
                2;
            return {std::string(padding > 0 ? padding : 0, ' ') + message};
        }
        arrange(viewport);
        avui::Canvas canvas(viewport);
        avui::Painter painter(canvas, avui::Rect{avui::Point{0, 0}, viewport});
        for (const auto& root : tree_->roots()) {
            root->paint(painter);
        }
        std::vector<std::string> rows;
        for (std::int32_t y = 0; y < viewport.height; ++y) {
            std::string row;
            for (std::int32_t x = 0; x < viewport.width; ++x) {
                row += canvas.cell(avui::Point{x, y}).grapheme;
            }
            const std::size_t last = row.find_last_not_of(' ');
            if (last == std::string::npos) {
                continue;
            }
            rows.push_back(row.substr(0, last + 1));
        }
        return rows;
    }

    bool within_dialog(const avui::events::Node* widget) const {
        const avui::events::Node* overlay =
            tree_->find(dialog_->overlay_root_id());
        const avui::events::Node* current = widget;
        while (current != nullptr) {
            if (current == overlay) {
                return true;
            }
            current = current->parent_node();
        }
        return false;
    }

    void key(const std::string& spelling) {
        router_.dispatch_input(emitter_.emit("input.key.pressed",
                                             {{"key", spelling},
                                              {"text", nullptr},
                                              {"repeat", false}}));
    }

    void type_text(const std::string& text) {
        router_.dispatch_input(emitter_.emit("input.text", {{"text", text}}));
    }

    avui::VirtualClock clock_;
    avui::Application application_;
    avui::EventEmitter emitter_;
    avui::commands::CommandRegistry commands_;
    avui::focus::FocusManager focus_;
    avui::events::Router router_;
    std::unique_ptr<avui::WidgetTree> tree_;
    avui::widgets::Stack* root_ = nullptr;
    avui::widgets::TextInput* host_ = nullptr;
    avui::widgets::TextInput* port_ = nullptr;
    avui::widgets::RadioGroup* verbosity_ = nullptr;
    avui::widgets::Checkbox* autorefresh_ = nullptr;
    avui::widgets::Button* save_ = nullptr;
    avui::widgets::Label* status_ = nullptr;
    avui::widgets::Label* findings_ = nullptr;
    avui::widgets::Dialog* dialog_ = nullptr;
    ConsoleState state_;
    int quit_invocations_ = 0;
};

} // namespace

int main() {
    Console console;
    nlohmann::json summary;
    int exit_code = 0;
    try {
        summary = console.run_scenario();
    } catch (const avui::Error& error) {
        std::fprintf(stderr, "admin console scenario failed: %s\n",
                     error.code().c_str());
        exit_code = 1;
    }
    console.close();
    if (exit_code != 0) {
        return exit_code;
    }
    std::printf("--- summary ---\n%s\n", summary.dump(2).c_str());
    const bool complete =
        summary.value("dialog_applied", false) &&
        summary.value("dialog_painted", false) &&
        summary.value("dialog_was_modal", false) &&
        summary.value("emergency_focused", false) &&
        summary.value("emergency_unfocused", false) &&
        summary.value("host_value", "") == "db-primary.internal" &&
        summary.value("port_value", "") == "8443";
    if (!complete) {
        std::fprintf(stderr, "admin console scenario outcomes incomplete\n");
        return 1;
    }
    return 0;
}
