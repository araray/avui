#include <gtest/gtest.h>

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <deque>
#include <filesystem>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#ifndef _WIN32
#include <sys/stat.h>
#endif

#include <avui/backend/ansi_vt.hpp>
#include <avui/backend/ansi_vt/memory_transport.hpp>

#include "probe.hpp"

namespace avui::backend::ansi_vt {
namespace {

class FakeTerminal final : public TerminalTransport {
public:
    enum class WriteAction { Succeed, WouldBlock, Fatal };

    void acquire() override {
        operations.push_back("acquire");
        acquired_ = true;
    }
    void restore_input() noexcept override {
        operations.push_back("restore_input");
        input_restored = true;
    }
    void release() noexcept override {
        if (acquired_ && !input_restored) {
            restore_input();
        }
        operations.push_back("release");
        acquired_ = false;
    }
    bool acquired() const noexcept override { return acquired_; }
    std::string_view backend_name() const noexcept override {
        return backend_name_value;
    }
    std::string_view discovery_source() const noexcept override {
        return discovery_source_value;
    }
    std::string_view terminal_cache_key() const noexcept override {
        return terminal_cache_key_value;
    }

    Size query_size() const override { return reported_size; }
    TerminfoHints terminfo_hints() const override { return terminfo; }

    ReadResult read(std::size_t max_bytes) override {
        EXPECT_GT(max_bytes, 0u);
        if (reads.empty()) {
            return ReadResult{ReadStatus::WouldBlock, {}};
        }
        ReadResult result = std::move(reads.front());
        reads.pop_front();
        return result;
    }

    bool wait_readable(std::int64_t timeout_ms) override {
        ++wait_calls;
        last_wait_timeout_ms = timeout_ms;
        return !reads.empty() && reads.front().status != ReadStatus::WouldBlock;
    }

    bool wait_for_activity(std::int64_t timeout_ms) override {
        return wait_readable(timeout_ms);
    }

    bool write_all(std::string_view bytes) override {
        writes.emplace_back(bytes);
        operations.push_back("write");
        WriteAction action = WriteAction::Succeed;
        if (!write_actions.empty()) {
            action = write_actions.front();
            write_actions.pop_front();
        }
        if (action == WriteAction::Fatal) {
            throw BackendError(BackendErrorKind::Fatal, "commit",
                               "fake terminal loss");
        }
        return action == WriteAction::Succeed;
    }

    bool consume_resize_notification() override {
        if (resize_notifications == 0) {
            return false;
        }
        --resize_notifications;
        return true;
    }

    TerminalControl consume_control_notification() override {
        if (control_notifications.empty()) {
            return TerminalControl::None;
        }
        const TerminalControl selected = control_notifications.front();
        control_notifications.pop_front();
        return selected;
    }

    TerminalSuspension consume_suspend_notification() override {
        if (suspension_notifications.empty()) {
            return TerminalSuspension::None;
        }
        const TerminalSuspension selected = suspension_notifications.front();
        suspension_notifications.pop_front();
        return selected;
    }

    void complete_background_stop() override { ++stop_completions; }
    void reenter_negotiated_input() override { ++reentries; }

    void input_modes_changed(bool focus_events, MouseMode mouse) override {
        native_focus_events = focus_events;
        native_mouse = mouse;
        ++native_mode_changes;
    }
    std::uint64_t input_bytes_dropped() const noexcept override {
        return native_input_bytes_dropped;
    }

    bool acquired_ = false;
    bool input_restored = false;
    std::string backend_name_value = "ansi-vt";
    std::string discovery_source_value = "terminfo";
    std::string terminal_cache_key_value;
    Size reported_size{20, 5};
    TerminfoHints terminfo;
    std::deque<ReadResult> reads;
    std::deque<WriteAction> write_actions;
    std::size_t resize_notifications = 0;
    std::deque<TerminalControl> control_notifications;
    std::deque<TerminalSuspension> suspension_notifications;
    std::size_t stop_completions = 0;
    std::size_t reentries = 0;
    std::size_t wait_calls = 0;
    std::size_t native_mode_changes = 0;
    std::uint64_t native_input_bytes_dropped = 0;
    std::int64_t last_wait_timeout_ms = -1;
    bool native_focus_events = false;
    MouseMode native_mouse = MouseMode::None;
    std::vector<std::string> writes;
    std::vector<std::string> operations;
};

class TempDirectory {
public:
    TempDirectory() {
        const auto nonce = std::chrono::steady_clock::now()
                               .time_since_epoch()
                               .count();
        const std::filesystem::path base =
            std::filesystem::temp_directory_path();
        std::error_code error;
        for (int attempt = 0; attempt < 32; ++attempt) {
            path_ = base / ("avui-probe-cache-" + std::to_string(nonce) +
                            "-" + std::to_string(attempt));
            if (std::filesystem::create_directory(path_, error)) {
#ifndef _WIN32
                std::filesystem::permissions(
                    path_, std::filesystem::perms::owner_all,
                    std::filesystem::perm_options::replace, error);
                if (error) {
                    break;
                }
#endif
                return;
            }
            if (error && error != std::errc::file_exists) {
                break;
            }
            error.clear();
        }
        throw std::runtime_error("temporary directory creation failed");
    }
    ~TempDirectory() {
        std::error_code ignored;
        std::filesystem::remove_all(path_, ignored);
    }
    const std::filesystem::path& path() const { return path_; }

private:
    std::filesystem::path path_;
};

struct BackendFixture {
    VirtualClock clock;
    std::uint64_t sequence = 0;
    FakeTerminal* terminal = nullptr;
    std::unique_ptr<AnsiVtBackend> backend;

    explicit BackendFixture(AnsiVtBackend::Config config = {}) {
        auto fake = std::make_unique<FakeTerminal>();
        terminal = fake.get();
        terminal->terminfo.available = true;
        terminal->terminfo.colors = 256;
        terminal->terminfo.cursor_control = true;
        terminal->terminfo.bold = true;
        terminal->terminfo.dim = true;
        terminal->terminfo.italic = true;
        terminal->terminfo.underline = true;
        terminal->terminfo.reverse = true;
        terminal->terminfo.strike = true;
        terminal->terminfo.title = true;

        if (!config.environment.has_value()) {
            EnvHints env;
            env.term = "xterm-256color";
            env.lang = "C.UTF-8";
            config.environment = env;
        }
        backend = std::make_unique<AnsiVtBackend>(
            std::move(fake), clock, [this] { return ++sequence; },
            std::move(config));
    }
};

TEST(AnsiVtBackend, InitializeDiscoversAndShutdownRestoresInFixedOrder) {
    BackendFixture fixture;
    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_EQ(profile.backend.name, "ansi-vt");
    EXPECT_EQ(profile.size, (Size{20, 5}));
    EXPECT_TRUE(profile.output.cursor_control);
    ASSERT_EQ(fixture.terminal->writes.size(), 1u);
    EXPECT_EQ(fixture.terminal->writes[0],
              "\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m");

    fixture.backend->shutdown();
    fixture.backend->shutdown();
    EXPECT_TRUE(fixture.terminal->input_restored);
    ASSERT_GE(fixture.terminal->operations.size(), 4u);
    const auto end = fixture.terminal->operations.end();
    EXPECT_EQ(*(end - 4), "write");
    EXPECT_EQ(*(end - 3), "restore_input");
    EXPECT_EQ(*(end - 2), "write");
    EXPECT_EQ(*(end - 1), "release");
    EXPECT_NE(fixture.terminal->writes[1].find("\x1b[?1049l"),
              std::string::npos);
    EXPECT_EQ(fixture.terminal->writes[2], "\x1b[?25h");
}

TEST(AnsiVtBackend, NativeTransportPublishesWindowsPlatformEvidence) {
    AnsiVtBackend::Config config;
    config.environment = EnvHints{};
    BackendFixture fixture(config);
    fixture.terminal->backend_name_value = "windows-console";
    fixture.terminal->discovery_source_value = "windows-console";
    fixture.terminal->terminal_cache_key_value = "windows-console-vt";
    fixture.terminal->terminfo.truecolor = true;
    fixture.terminal->terminfo.cursor_shape = true;
    fixture.terminal->terminfo.mouse_mode = MouseMode::Sgr1006;
    fixture.terminal->terminfo.focus_events = true;
    fixture.terminal->terminfo.bracketed_paste = false;
    fixture.terminal->terminfo.keyboard_protocol = KeyboardProtocol::Legacy;
    fixture.terminal->terminfo.hyperlinks = false;
    fixture.terminal->terminfo.synchronized_output = false;
    fixture.terminal->terminfo.utf8 = true;

    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_EQ(profile.backend.name, "windows-console");
    EXPECT_EQ(profile.color.level, ColorLevel::TrueColor);
    EXPECT_TRUE(profile.output.cursor_shape);
    EXPECT_EQ(profile.input.mouse, MouseMode::Sgr1006);
    EXPECT_TRUE(profile.input.focus_events);
    EXPECT_FALSE(profile.input.bracketed_paste);
    EXPECT_TRUE(profile.unicode.utf8);
    EXPECT_EQ(profile.terminal.cache_key, "windows-console-vt");
    EXPECT_EQ(profile.discovery.sources,
              (std::vector<std::string>{"windows-console"}));
    EXPECT_EQ(profile.to_json()["backend"]["name"], "windows-console");
}

TEST(AnsiVtBackend, DumbTerminalRefusesInteractiveAndRollsBack) {
    AnsiVtBackend::Config config;
    EnvHints env;
    env.term = "dumb";
    env.colorterm = "truecolor";
    config.environment = env;
    BackendFixture fixture(config);

    try {
        fixture.backend->initialize();
        FAIL() << "TERM=dumb must refuse interactive acquisition";
    } catch (const BackendError& error) {
        EXPECT_EQ(error.kind(), BackendErrorKind::Fatal);
        EXPECT_EQ(error.operation(), "initialize");
    }
    EXPECT_FALSE(fixture.terminal->acquired());
    EXPECT_TRUE(fixture.terminal->input_restored);
    EXPECT_FALSE(fixture.backend->initialized());
}

// Covers AVUI-BCK-012 and AVUI-REN-015: one synchronized
// transaction emits the exact catalog bytes (truecolor SGR, ?2026
// brackets, OSC 8 link, title, cursor) and nothing else.
TEST(AnsiVtBackend, EncodesOneExactTruecolorSynchronizedTransaction) {
    AnsiVtBackend::Config config;
    config.color_level_override = ColorLevel::TrueColor;
    config.probe_results.enabled = true;
    config.probe_results.synchronized_output = true;
    config.probe_results.hyperlinks = true;
    BackendFixture fixture(config);
    fixture.backend->initialize();

    Style style;
    style.fg = Color::rgb(1, 2, 3);
    style.bg = Color::indexed(200);
    style.attrs = Attr::Bold | Attr::Italic | Attr::Strike;
    Cell linked;
    linked.grapheme = "A";
    linked.link = "https://example.test/a";
    std::vector<Cell> cells{linked, Cell::wide_lead("你"),
                            Cell::wide_continuation()};

    fixture.backend->begin_transaction();
    fixture.backend->write_run(Point{2, 1}, style, cells);
    fixture.backend->set_title("safe title");
    fixture.backend->set_cursor(
        Cursor{Point{5, 2}, CursorShape::Bar, true, false});
    EXPECT_TRUE(fixture.backend->commit());

    ASSERT_EQ(fixture.terminal->writes.size(), 2u);
    EXPECT_EQ(
        fixture.terminal->writes[1],
        "\x1b[?2026h"
        "\x1b[2;3H\x1b[0;1;3;9;38;2;1;2;3;48;5;200m"
        "\x1b]8;;https://example.test/a\x1b\\A\x1b]8;;\x1b\\你"
        "\x1b]2;safe title\x1b\\"
        "\x1b[3;6H\x1b[6 q\x1b[?25h"
        "\x1b[?2026l");
    EXPECT_EQ(fixture.backend->commits_attempted(), 1u);
    EXPECT_EQ(fixture.backend->commits_succeeded(), 1u);
}

TEST(AnsiVtBackend, ClearClipsAndUsesAbsoluteMovesWithDegradedColor) {
    AnsiVtBackend::Config config;
    config.color_level_override = ColorLevel::Colors8;
    BackendFixture fixture(config);
    fixture.backend->initialize();

    Style style;
    style.fg = Color::named(1);
    style.bg = Color::default_color();
    fixture.backend->begin_transaction();
    fixture.backend->clear_region(Rect{-1, 0, 4, 2}, style);
    fixture.backend->hide_cursor();
    ASSERT_TRUE(fixture.backend->commit());

    ASSERT_EQ(fixture.terminal->writes.size(), 2u);
    EXPECT_EQ(fixture.terminal->writes[1],
              "\x1b[1;1H\x1b[0;31;49m   "
              "\x1b[2;1H\x1b[0;31;49m   \x1b[?25l");
}

TEST(AnsiVtBackend, UnsafeOrUnsupportedOscPayloadsNeverReachTheTerminal) {
    AnsiVtBackend::Config config;
    config.max_title_bytes = 4;
    config.probe_results.enabled = true;
    config.probe_results.hyperlinks = true;
    BackendFixture fixture(config);
    fixture.backend->initialize();

    Cell cell;
    cell.grapheme = "x";
    cell.link = std::string("https://bad/") + '\x07';
    fixture.backend->begin_transaction();
    fixture.backend->write_run(Point{0, 0}, Style{}, {cell});
    fixture.backend->set_title("ééé");
    fixture.backend->hide_cursor();
    ASSERT_TRUE(fixture.backend->commit());

    const std::string& output = fixture.terminal->writes[1];
    EXPECT_EQ(output.find("https://bad"), std::string::npos);
    EXPECT_NE(output.find("\x1b]2;éé\x1b\\"), std::string::npos);
    EXPECT_EQ(fixture.backend->hyperlinks_dropped(), 1u);
}

TEST(AnsiVtBackend, InputModesAreCapabilityNegotiatedAndReversible) {
    AnsiVtBackend::Config config;
    config.probe_results.enabled = true;
    config.probe_results.keyboard_protocol = KeyboardProtocol::Kitty;
    BackendFixture fixture(config);
    fixture.backend->initialize();

    InputModes requested;
    requested.bracketed_paste = true;
    requested.focus_events = true;
    requested.mouse = MouseMode::Sgr1006;
    requested.keyboard_enhancement = true;
    EXPECT_EQ(fixture.backend->set_input_modes(requested), requested);
    EXPECT_EQ(fixture.terminal->native_mode_changes, 1u);
    EXPECT_TRUE(fixture.terminal->native_focus_events);
    EXPECT_EQ(fixture.terminal->native_mouse, MouseMode::Sgr1006);
    ASSERT_EQ(fixture.terminal->writes.size(), 2u);
    EXPECT_EQ(fixture.terminal->writes[1],
              "\x1b[?2004h\x1b[?1004h"
              "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1016l"
              "\x1b[?1000h\x1b[?1006h\x1b[>25u");

    EXPECT_EQ(fixture.backend->set_input_modes(InputModes{}), InputModes{});
    EXPECT_EQ(fixture.terminal->native_mode_changes, 2u);
    EXPECT_FALSE(fixture.terminal->native_focus_events);
    EXPECT_EQ(fixture.terminal->native_mouse, MouseMode::None);
    ASSERT_EQ(fixture.terminal->writes.size(), 3u);
    EXPECT_EQ(fixture.terminal->writes[2],
              "\x1b[?2004l\x1b[?1004l"
              "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1016l\x1b[<u");
}

TEST(AnsiVtBackend, KeyboardPolicyValidatesFlagsAndDerivesTheTextGate) {
    // AVUI-BCK-016: flags are a bounded kitty bitmask; the config-scoped
    // policy and the normalizer's own flag both feed the derived
    // associated-text gate.
    const KeyboardEnhancementPolicy defaults;
    EXPECT_EQ(defaults.flags, 25);
    EXPECT_EQ(defaults.push_flags(), 25);
    EXPECT_EQ(defaults.enabled(), true);

    KeyboardEnhancementPolicy disambiguate_only;
    disambiguate_only.flags = kKittyFlagDisambiguate;
    EXPECT_EQ(disambiguate_only.push_flags(), 1);

    KeyboardEnhancementPolicy no_text;
    no_text.allow_associated_text = false;
    EXPECT_EQ(no_text.push_flags(), 9);

    KeyboardEnhancementPolicy legacy;
    legacy.flags = 0;
    EXPECT_FALSE(legacy.enabled());

    for (const int bad_flags : {32, -1}) {
        AnsiVtBackend::Config invalid;
        invalid.keyboard_enhancement_policy.flags = bad_flags;
        BackendFixture fixture(invalid);
        EXPECT_THROW(fixture.backend->initialize(), BackendError);
    }

    // The backend derives the effective gate: policy text disallowed or
    // flag 16 absent both drop the CSI u text parameter.
    const std::pair<int, bool> gate_off[] = {
        {25, false}, {9, true}, {1, true}};
    for (const auto& [flags, allow_text] : gate_off) {
        AnsiVtBackend::Config config;
        config.probe_results.enabled = true;
        config.probe_results.keyboard_protocol = KeyboardProtocol::Kitty;
        config.keyboard_enhancement_policy.flags = flags;
        config.keyboard_enhancement_policy.allow_associated_text = allow_text;
        BackendFixture fixture(config);
        fixture.backend->initialize();
        fixture.terminal->reads.push_back(
            ReadResult{ReadStatus::Data, "\x1b[97;5;97u"});
        const auto event = fixture.backend->poll_event();
        ASSERT_TRUE(event.has_value());
        EXPECT_EQ(event->type, "input.key.pressed");
        EXPECT_EQ(event->payload["key"], "Ctrl+A");
    }

    // Default policy: associated text wins over the modified report.
    AnsiVtBackend::Config config;
    config.probe_results.enabled = true;
    config.probe_results.keyboard_protocol = KeyboardProtocol::Kitty;
    BackendFixture fixture(config);
    fixture.backend->initialize();
    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::Data, "\x1b[97;5;97u"});
    const auto event = fixture.backend->poll_event();
    ASSERT_TRUE(event.has_value());
    EXPECT_EQ(event->type, "input.text");
    EXPECT_EQ(event->payload["text"], "a");
}

TEST(AnsiVtBackend, KittyPushBytesFollowPolicyAndProbeGate) {
    // AVUI-BCK-016 acceptance: the push is probe-gated and carries the
    // policy flags; a LEGACY downgrade never pushes and a non-kitty
    // profile receives no kitty writes at all.
    const InputModes requested{true, true, MouseMode::None, true};
    const KeyboardEnhancementPolicy policies[] = {
        KeyboardEnhancementPolicy{},
        KeyboardEnhancementPolicy{kKittyFlagDisambiguate, true},
        KeyboardEnhancementPolicy{kKittyFlagDisambiguate |
                                     kKittyFlagReportAllKeys,
                                 false},
    };
    const std::string pushed[] = {"\x1b[>25u", "\x1b[>1u", "\x1b[>9u"};
    for (std::size_t i = 0; i < 3; ++i) {
        AnsiVtBackend::Config config;
        config.probe_results.enabled = true;
        config.probe_results.keyboard_protocol = KeyboardProtocol::Kitty;
        config.keyboard_enhancement_policy = policies[i];
        BackendFixture fixture(config);
        fixture.backend->initialize();

        const InputModes effective =
            fixture.backend->set_input_modes(requested);
        EXPECT_TRUE(effective.keyboard_enhancement);
        ASSERT_FALSE(fixture.terminal->writes.empty());
        EXPECT_NE(fixture.terminal->writes.back().find(pushed[i]),
                  std::string::npos);

        // Reversible: dropping the request pops with the protocol's pop.
        EXPECT_FALSE(
            fixture.backend->set_input_modes(InputModes{})
                .keyboard_enhancement);
        EXPECT_NE(fixture.terminal->writes.back().find("\x1b[<u"),
                  std::string::npos);
    }

    // flags=0 selects LEGACY: enhancement never negotiates on, so the
    // request degrades to no push and no kitty bytes are written.
    AnsiVtBackend::Config legacy_config;
    legacy_config.probe_results.enabled = true;
    legacy_config.probe_results.keyboard_protocol = KeyboardProtocol::Kitty;
    legacy_config.keyboard_enhancement_policy.flags = 0;
    BackendFixture legacy_fixture(legacy_config);
    legacy_fixture.backend->initialize();
    const std::size_t writes_before = legacy_fixture.terminal->writes.size();
    const InputModes legacy_effective =
        legacy_fixture.backend->set_input_modes(requested);
    EXPECT_FALSE(legacy_effective.keyboard_enhancement);
    EXPECT_EQ(legacy_effective, (InputModes{true, true, MouseMode::None,
                                           false}));
    EXPECT_EQ(legacy_fixture.terminal->writes.size(), writes_before + 1);
    EXPECT_EQ(legacy_fixture.terminal->writes.back().find("\x1b[>"),
             std::string::npos);
    EXPECT_EQ(legacy_fixture.terminal->writes.back().find("\x1b[<u"),
             std::string::npos);

    // Non-kitty profile: zero kitty writes even with the default policy.
    AnsiVtBackend::Config plain_config;
    BackendFixture plain_fixture(plain_config);
    plain_fixture.backend->initialize();
    ASSERT_EQ(plain_fixture.terminal->writes.size(), 1u); // setup only
    const InputModes plain_effective =
        plain_fixture.backend->set_input_modes(requested);
    EXPECT_FALSE(plain_effective.keyboard_enhancement);
    for (const std::string& write : plain_fixture.terminal->writes) {
        EXPECT_EQ(write.find("\x1b[>"), std::string::npos);
        EXPECT_EQ(write.find("\x1b[<u"), std::string::npos);
    }
}

TEST(AnsiVtBackend, SuspendPumpStopsRenamesAndContinueRenegotiates) {
    // AVUI-PORT-012 in-process leg over the fake transport: the stop pump
    // restores input, hands the stop to the transport, and returns before
    // reading; the continue pump re-enters, renegotiates the full mode
    // set, and requests full damage.
    AnsiVtBackend::Config config;
    config.probe_results.enabled = true;
    config.probe_results.keyboard_protocol = KeyboardProtocol::Kitty;
    BackendFixture fixture(config);
    fixture.backend->initialize();

    const InputModes requested{true, true, MouseMode::Sgr1006, true};
    const InputModes effective = fixture.backend->set_input_modes(requested);
    EXPECT_TRUE(effective.keyboard_enhancement);
    ASSERT_EQ(fixture.terminal->writes.size(), 2u);
    const std::string modes_write = fixture.terminal->writes.back();
    EXPECT_EQ(fixture.terminal->stop_completions, 0u);
    EXPECT_EQ(fixture.terminal->reentries, 0u);
    EXPECT_FALSE(fixture.backend->take_full_damage_request());

    // Stop: cooked restore + seamed stop, and the pump returns before
    // feeding the staged input.
    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::Data, "\x1b[97;5;97u"});
    fixture.terminal->suspension_notifications.push_back(
        TerminalSuspension::Stop);
    EXPECT_FALSE(fixture.backend->poll_event().has_value());
    EXPECT_EQ(fixture.terminal->stop_completions, 1u);
    EXPECT_EQ(fixture.terminal->reentries, 0u);
    EXPECT_TRUE(fixture.terminal->input_restored);
    EXPECT_EQ(fixture.backend->pending_events(), 0u);
    EXPECT_FALSE(fixture.backend->take_full_damage_request());

    // Continue: re-entry, full renegotiation, decoder reset, full damage,
    // and the staged CSI u report still decodes in the same pump.
    fixture.terminal->suspension_notifications.push_back(
        TerminalSuspension::Continue);
    const auto event = fixture.backend->poll_event();
    ASSERT_TRUE(event.has_value());
    EXPECT_EQ(event->type, "input.text");
    EXPECT_EQ(event->payload["text"], "a");
    EXPECT_EQ(fixture.terminal->reentries, 1u);
    EXPECT_TRUE(fixture.backend->take_full_damage_request());
    EXPECT_FALSE(fixture.backend->take_full_damage_request());
    ASSERT_EQ(fixture.terminal->writes.size(), 3u);
    EXPECT_EQ(fixture.terminal->writes.back(), modes_write);
    EXPECT_FALSE(fixture.backend->poll_event().has_value());
}

TEST(AnsiVtBackend, RawInputNormalizesAndEofBecomesLifecycleIntent) {
    BackendFixture fixture;
    fixture.backend->initialize();
    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::Data, "a\x1b[A"});
    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::EndOfInput, {}});

    const auto text = fixture.backend->poll_event();
    ASSERT_TRUE(text.has_value());
    EXPECT_EQ(text->type, "input.text");
    EXPECT_EQ(text->payload["text"], "a");
    const auto key = fixture.backend->poll_event();
    ASSERT_TRUE(key.has_value());
    EXPECT_EQ(key->type, "input.key.pressed");
    EXPECT_EQ(key->payload["key"], "Up");
    EXPECT_FALSE(fixture.backend->poll_event().has_value());
    EXPECT_TRUE(fixture.backend->take_shutdown_request());
    EXPECT_FALSE(fixture.backend->take_shutdown_request());
}

TEST(AnsiVtBackend, NativeControlsEnterNormalizedQueueAndCannotTearPaint) {
    BackendFixture fixture;
    fixture.backend->initialize();
    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::Data, "x"});
    fixture.terminal->control_notifications.push_back(
        TerminalControl::Interrupt);

    fixture.backend->begin_transaction();
    Cell painted;
    painted.grapheme = "A";
    fixture.backend->write_run(Point{0, 0}, Style{}, {painted});
    const auto interrupted = fixture.backend->poll_event();
    ASSERT_TRUE(interrupted.has_value());
    EXPECT_EQ(interrupted->type, "input.key.pressed");
    EXPECT_EQ(interrupted->payload["key"], "Ctrl+C");
    fixture.backend->hide_cursor();
    EXPECT_TRUE(fixture.backend->commit());

    const auto text = fixture.backend->poll_event();
    ASSERT_TRUE(text.has_value());
    EXPECT_EQ(text->type, "input.text");
    EXPECT_EQ(text->payload["text"], "x");

    fixture.terminal->control_notifications.push_back(TerminalControl::Quit);
    const auto quit = fixture.backend->poll_event();
    ASSERT_TRUE(quit.has_value());
    EXPECT_EQ(quit->type, "input.key.pressed");
    EXPECT_EQ(quit->payload["key"], "Ctrl+\\");
    EXPECT_EQ(fixture.backend->commits_attempted(), 1u);
    EXPECT_EQ(fixture.backend->commits_succeeded(), 1u);
}

TEST(AnsiVtBackend, ReacquisitionDropsStaleDecoderAndLifecycleState) {
    BackendFixture fixture;
    fixture.backend->initialize();
    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::Data, "\x1b"});
    EXPECT_FALSE(fixture.backend->poll_event().has_value());

    fixture.backend->shutdown();
    fixture.terminal->reported_size = Size{30, 8};
    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_EQ(profile.size, (Size{30, 8}));
    EXPECT_FALSE(fixture.backend->take_shutdown_request());
    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::Data, "x"});
    const auto text = fixture.backend->poll_event();
    ASSERT_TRUE(text.has_value());
    EXPECT_EQ(text->type, "input.text");
    EXPECT_EQ(text->payload["text"], "x");
    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::EndOfInput, {}});
    EXPECT_FALSE(fixture.backend->poll_event().has_value());
    EXPECT_TRUE(fixture.backend->wait_for_event(0));
    fixture.backend->shutdown();
    (void)fixture.backend->initialize();
    EXPECT_FALSE(fixture.backend->take_shutdown_request());
    EXPECT_EQ(std::count(fixture.terminal->operations.begin(),
                         fixture.terminal->operations.end(), "acquire"),
              3);
}

TEST(AnsiVtBackend, ResizeIsCoalescedAndEmittedOnlyAfterSettle) {
    BackendFixture fixture;
    fixture.backend->initialize();
    fixture.terminal->reported_size = Size{40, 12};
    fixture.terminal->resize_notifications = 1;

    EXPECT_FALSE(fixture.backend->poll_event().has_value());
    fixture.clock.advance_ms(kResizeDebounceMs - 1);
    EXPECT_FALSE(fixture.backend->poll_event().has_value());
    EXPECT_EQ(fixture.backend->size(), (Size{20, 5}));
    fixture.clock.advance_ms(1);
    const auto resized = fixture.backend->poll_event();
    ASSERT_TRUE(resized.has_value());
    EXPECT_EQ(resized->type, "view.resized");
    EXPECT_EQ(resized->phase, EventPhase::Direct);
    EXPECT_EQ(resized->payload["old"]["width"], 20);
    EXPECT_EQ(resized->payload["new"]["height"], 12);
    EXPECT_EQ(fixture.backend->size(), (Size{40, 12}));
}

TEST(AnsiVtBackend, OutputBoundsAndRepeatedWouldBlockBecomeTypedFailure) {
    AnsiVtBackend::Config config;
    config.max_transaction_bytes = 32;
    config.fatal_after_recoverable_commits = 2;
    BackendFixture fixture(config);
    fixture.backend->initialize();

    Cell long_cell;
    long_cell.grapheme = std::string(80, 'x');
    fixture.backend->begin_transaction();
    fixture.backend->write_run(Point{0, 0}, Style{}, {long_cell});
    fixture.backend->hide_cursor();
    EXPECT_FALSE(fixture.backend->commit());

    fixture.terminal->write_actions.push_back(
        FakeTerminal::WriteAction::WouldBlock);
    fixture.backend->begin_transaction();
    fixture.backend->hide_cursor();
    EXPECT_THROW(fixture.backend->commit(), BackendError);
    EXPECT_EQ(fixture.backend->commits_succeeded(), 0u);
}

TEST(AnsiVtBackend, MalformedWideRunsFailBeforeAnyCommitWrite) {
    BackendFixture fixture;
    fixture.backend->initialize();
    fixture.backend->begin_transaction();
    const std::size_t writes_before = fixture.terminal->writes.size();
    EXPECT_THROW(fixture.backend->write_run(Point{0, 0}, Style{},
                                            {Cell::wide_lead("你")}),
                 BackendError);
    EXPECT_EQ(fixture.terminal->writes.size(), writes_before);
}

TEST(AnsiVtBackend, InputQueueBoundIsEnforcedAndCounted) {
    AnsiVtBackend::Config config;
    config.max_pending_events = 1;
    BackendFixture fixture(config);
    fixture.backend->initialize();
    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::Data, "abc"});
    fixture.terminal->native_input_bytes_dropped = 7;
    ASSERT_TRUE(fixture.backend->poll_event().has_value());
    EXPECT_EQ(fixture.backend->input_events_dropped(), 2u);
    EXPECT_EQ(fixture.backend->input_bytes_dropped(), 7u);
}

TEST(AnsiVtBackend, LiveProbesRefineCapabilitiesAndPreserveUserInput) {
    AnsiVtBackend::Config config;
    config.enable_active_probes = true;
    config.enable_probe_cache = false;
    config.probe_timeout_ms = 73;
    BackendFixture fixture(config);
    fixture.terminal->reads.push_back(ReadResult{
        ReadStatus::Data,
        "z\x1b[?1;2c\x1bP>|kitty(0.42)\x1b\\"
        "\x1b[1;3R\x1b[1;4R\x1b[?1u"});

    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_EQ(profile.discovery.probes,
              (std::vector<std::string>{"da1", "xtversion", "width",
                                        "kitty-keyboard"}));
    EXPECT_EQ(profile.discovery.probe_timeout_ms, 73);
    EXPECT_EQ(profile.terminal.program, "kitty(0.42)");
    EXPECT_TRUE(profile.unicode.emoji_wide);
    EXPECT_EQ(profile.unicode.ambiguous_width, AmbiguousWidth::Narrow);
    EXPECT_EQ(profile.input.keyboard_protocol, KeyboardProtocol::Kitty);
    EXPECT_TRUE(profile.output.synchronized_output);
    EXPECT_TRUE(profile.output.hyperlinks);
    ASSERT_GE(fixture.terminal->writes.size(), 2u);
    EXPECT_NE(fixture.terminal->writes[0].find("\x1b[c\x1b[>q"),
              std::string::npos);
    EXPECT_NE(fixture.terminal->writes[0].find("\x1b[?u"),
              std::string::npos);
    EXPECT_EQ(fixture.terminal->last_wait_timeout_ms, 73);

    const auto preserved = fixture.backend->poll_event();
    ASSERT_TRUE(preserved.has_value());
    EXPECT_EQ(preserved->type, "input.text");
    EXPECT_EQ(preserved->payload["text"], "z");
}

TEST(AnsiVtBackend, ProbeCacheAvoidsASecondTerminalRoundTrip) {
    TempDirectory temp;
    const std::filesystem::path cache = temp.path() / "probes.json";
    AnsiVtBackend::Config config;
    config.enable_active_probes = true;
    config.probe_cache_path = cache;

    {
        BackendFixture first(config);
        first.terminal->reads.push_back(ReadResult{
            ReadStatus::Data,
            "\x1b[?1;2c\x1bP>|kitty(0.42)\x1b\\\x1b[1;3R"
            "\x1b[1;4R\x1b[?1u"});
        first.backend->initialize();
        first.backend->shutdown();
    }
    ASSERT_TRUE(std::filesystem::exists(cache));
#ifndef _WIN32
    struct stat info {};
    ASSERT_EQ(::stat(cache.c_str(), &info), 0);
    EXPECT_EQ(info.st_mode & 0777, 0600);
#endif

    BackendFixture second(config);
    const CapabilityProfile& profile = second.backend->initialize();
    EXPECT_NE(std::find(profile.discovery.sources.begin(),
                        profile.discovery.sources.end(), "probe-cache"),
              profile.discovery.sources.end());
    EXPECT_EQ(profile.terminal.program, "kitty(0.42)");
    EXPECT_EQ(second.terminal->wait_calls, 0u);
    ASSERT_EQ(second.terminal->writes.size(), 1u);
    EXPECT_EQ(second.terminal->writes[0],
              "\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m");
}

TEST(AnsiVtBackend, ProbeTimeoutDegradesWithoutHangingOrInventingEvidence) {
    AnsiVtBackend::Config config;
    config.enable_active_probes = true;
    config.enable_probe_cache = false;
    config.probe_timeout_ms = 41;
    BackendFixture fixture(config);
    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_TRUE(profile.discovery.probes.empty());
    EXPECT_EQ(fixture.terminal->wait_calls, 1u);
    EXPECT_EQ(fixture.terminal->last_wait_timeout_ms, 41);
    EXPECT_EQ(fixture.terminal->writes.size(), 2u); // query + setup
}

TEST(AnsiVtBackend, EndOfInputDuringLiveProbeFailsAndRestores) {
    AnsiVtBackend::Config config;
    config.enable_active_probes = true;
    config.enable_probe_cache = false;
    BackendFixture fixture(config);
    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::EndOfInput, {}});
    EXPECT_THROW(fixture.backend->initialize(), BackendError);
    EXPECT_FALSE(fixture.terminal->acquired());
    EXPECT_TRUE(fixture.terminal->input_restored);
}

TEST(AnsiVtBackend, CacheKeepsIndependentPerTermEntriesAndRejectsBadMode) {
    TempDirectory temp;
    const std::filesystem::path cache = temp.path() / "probes.json";
    ActiveProbeResults xterm;
    xterm.enabled = true;
    xterm.completed = {"da1"};
    xterm.cursor_control = true;
    ActiveProbeResults kitty = xterm;
    kitty.completed = {"da1", "kitty-keyboard"};
    kitty.keyboard_protocol = KeyboardProtocol::Kitty;
    store_probe_cache(cache, "xterm-256color", xterm);
    store_probe_cache(cache, "xterm-kitty", kitty);
    ASSERT_TRUE(load_probe_cache(cache, "xterm-256color").has_value());
    const auto loaded_kitty = load_probe_cache(cache, "xterm-kitty");
    ASSERT_TRUE(loaded_kitty.has_value());
    EXPECT_TRUE(loaded_kitty->cached);
    EXPECT_EQ(loaded_kitty->keyboard_protocol, KeyboardProtocol::Kitty);

#ifndef _WIN32
    ASSERT_EQ(::chmod(cache.c_str(), 0666), 0);
    EXPECT_FALSE(load_probe_cache(cache, "xterm-kitty").has_value());
#endif
}

// --- BCK-020: bounded fire-and-forget OSC52 clipboard producer (D19.6) ---

AnsiVtBackend::Config clipboard_config() {
    AnsiVtBackend::Config config;
    config.clipboard_write = "bounded";
    config.probe_results.enabled = true;
    config.probe_results.clipboard = true;
    return config;
}

TEST(AnsiVtBackend, ClipboardStaysOffWithoutOptIn) {
    AnsiVtBackend::Config config;
    config.probe_results.enabled = true;
    config.probe_results.clipboard = true;
    BackendFixture fixture(config);
    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_EQ(profile.output.clipboard, ClipboardMode::None);
    const std::size_t writes_before = fixture.terminal->writes.size();
    EXPECT_FALSE(fixture.backend->write_clipboard("hello"));
    EXPECT_EQ(fixture.terminal->writes.size(), writes_before);
    EXPECT_EQ(fixture.backend->clipboard_dropped(), 1u);
}

TEST(AnsiVtBackend, ClipboardWriteEmitsExactBoundedOsc52) {
    BackendFixture fixture(clipboard_config());
    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_EQ(profile.output.clipboard, ClipboardMode::Osc52);
    ASSERT_EQ(fixture.terminal->writes.size(), 1u); // startup only
    EXPECT_TRUE(fixture.backend->write_clipboard("hello"));
    ASSERT_EQ(fixture.terminal->writes.size(), 2u);
    EXPECT_EQ(fixture.terminal->writes[1], "\x1b]52;c;aGVsbG8=\x1b\\");
    EXPECT_EQ(fixture.backend->clipboard_dropped(), 0u);
}

TEST(AnsiVtBackend,
     ClipboardTruncationCountsDropAndWritesBoundedUtf8Prefix) {
    AnsiVtBackend::Config config = clipboard_config();
    config.max_clipboard_bytes = 4;
    BackendFixture fixture(config);
    fixture.backend->initialize();

    // "héllo" is 6 UTF-8 bytes; the 4-byte bound cuts at the sequence
    // boundary, leaving exactly "hél".
    EXPECT_TRUE(fixture.backend->write_clipboard("héllo"));
    ASSERT_EQ(fixture.terminal->writes.size(), 2u);
    EXPECT_EQ(fixture.terminal->writes[1], "\x1b]52;c;aMOpbA==\x1b\\");
    EXPECT_EQ(fixture.backend->clipboard_dropped(), 1u);

    // At the default 128 KiB bound the payload is exactly the bound: 131072
    // source bytes become 174764 base64 characters plus the OSC wrapper.
    BackendFixture bounded(clipboard_config());
    bounded.backend->initialize();
    EXPECT_TRUE(bounded.backend->write_clipboard(std::string(131073, 'x')));
    ASSERT_EQ(bounded.terminal->writes.size(), 2u);
    EXPECT_EQ(bounded.terminal->writes[1].size(), 7u + 174764u + 2u);
    EXPECT_EQ(bounded.terminal->writes[1].substr(0, 7), "\x1b]52;c;");
    EXPECT_EQ(bounded.terminal->writes[1].substr(174764u + 7),
              "\x1b\\");
    EXPECT_EQ(bounded.backend->clipboard_dropped(), 1u);
}

TEST(AnsiVtBackend, ClipboardDeclinesAreCountedWithZeroBytesOnTheWire) {
    // A non-affirming terminal (D19.6): bounded opt-in is not enough; the
    // probe must affirm OSC52 or the write declines before any bytes.
    AnsiVtBackend::Config config;
    config.clipboard_write = "bounded";
    config.probe_results.enabled = true;
    BackendFixture fixture(config);
    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_EQ(profile.output.clipboard, ClipboardMode::None);
    const std::size_t writes_before = fixture.terminal->writes.size();
    EXPECT_FALSE(fixture.backend->write_clipboard("hello"));
    EXPECT_EQ(fixture.terminal->writes.size(), writes_before);
    EXPECT_EQ(fixture.backend->clipboard_dropped(), 1u);
}

TEST(AnsiVtBackend, ClipboardTransportFailureCountsDropAndReturnsFalse) {
    BackendFixture fixture(clipboard_config());
    fixture.backend->initialize();
    fixture.terminal->write_actions.push_back(
        FakeTerminal::WriteAction::WouldBlock);
    EXPECT_FALSE(fixture.backend->write_clipboard("hello"));
    EXPECT_EQ(fixture.backend->clipboard_dropped(), 1u);
}

TEST(AnsiVtBackend, ClipboardRequiresInitializationAndValidConfig) {
    BackendFixture uninitialized(clipboard_config());
    EXPECT_THROW(uninitialized.backend->write_clipboard("x"), BackendError);

    AnsiVtBackend::Config spelling = clipboard_config();
    spelling.clipboard_write = "sometimes";
    BackendFixture misspelled(spelling);
    EXPECT_THROW(misspelled.backend->initialize(), BackendError);

    AnsiVtBackend::Config unbounded = clipboard_config();
    unbounded.max_clipboard_bytes = 0;
    BackendFixture zero_bound(unbounded);
    EXPECT_THROW(zero_bound.backend->initialize(), BackendError);
}

TEST(AnsiVtBackend, ClipboardXtversionAffirmsModernProgramsOnly) {
    AnsiVtBackend::Config config;
    config.enable_active_probes = true;
    config.enable_probe_cache = false;
    config.clipboard_write = "bounded";
    BackendFixture fixture(config);
    fixture.terminal->reads.push_back(ReadResult{
        ReadStatus::Data, "\x1b[?1;2c\x1bP>|foot(1.2.3)\x1b\\"});
    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_EQ(profile.output.clipboard, ClipboardMode::Osc52);

    BackendFixture vte(config);
    vte.terminal->reads.push_back(ReadResult{
        ReadStatus::Data, "\x1b[?1;2c\x1bP>|VTE(0.78)\x1b\\"});
    const CapabilityProfile& vte_profile = vte.backend->initialize();
    // vte answers XTVERSION for hyperlinks only; clipboard stays declined.
    EXPECT_EQ(vte_profile.output.clipboard, ClipboardMode::None);
    EXPECT_TRUE(vte_profile.output.hyperlinks);
}

TEST(AnsiVtBackend, ClipboardProbeCacheRoundTripsAffirmation) {
    TempDirectory temp;
    const std::filesystem::path cache = temp.path() / "probes.json";
    ActiveProbeResults results;
    results.enabled = true;
    results.completed = {"da1", "xtversion"};
    results.clipboard = false;
    store_probe_cache(cache, "xterm-256color", results);
    const auto loaded = load_probe_cache(cache, "xterm-256color");
    ASSERT_TRUE(loaded.has_value());
    ASSERT_TRUE(loaded->clipboard.has_value());
    EXPECT_FALSE(*loaded->clipboard);
}

// --- BCK-015/017/018/019: mouse ladder, mode probes, pixel geometry ---

constexpr const char* kMouseDisableAll =
    "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1016l";

InputModes with_mouse(MouseMode mode) {
    InputModes modes;
    modes.mouse = mode;
    return modes;
}

AnsiVtBackend::Config pixel_affirming_config() {
    // Full BCK-018 affirmation: in-band resize plus reported geometry.
    AnsiVtBackend::Config config;
    config.probe_results.enabled = true;
    config.probe_results.in_band_resize = true;
    config.probe_results.pixel_size = PixelSize{800, 600};
    return config;
}

struct LadderCase {
    MouseMode requested;
    MouseMode affirmed;
    bool in_band_resize = false;
    std::optional<PixelSize> pixel_size;
    MouseMode expected;
};

TEST(AnsiVtBackend, MouseLadderNegotiationClampsToAffirmedSupport) {
    // AVUI-BCK-015/AVUI-BCK-019 negotiation table: exact affirmations hold; requests
    // above the affirmed rank clamp to SGR1006 (or the weaker affirmed
    // mode); requests below it are affirmed by implication; pixel needs
    // BCK-018's affirmed geometry whatever the affirmed mouse mode.
    const std::vector<LadderCase> cases{
        {MouseMode::None, MouseMode::Sgr1006, false, std::nullopt,
         MouseMode::None},
        {MouseMode::Sgr1006, MouseMode::None, false, std::nullopt,
         MouseMode::None},
        {MouseMode::ButtonEvent1002, MouseMode::ButtonEvent1002, false,
         std::nullopt, MouseMode::ButtonEvent1002},
        {MouseMode::AnyMotion1003, MouseMode::AnyMotion1003, false,
         std::nullopt, MouseMode::AnyMotion1003},
        {MouseMode::Pixel1016, MouseMode::Pixel1016, true,
         PixelSize{800, 600}, MouseMode::Pixel1016},
        {MouseMode::ButtonEvent1002, MouseMode::Sgr1006, false, std::nullopt,
         MouseMode::Sgr1006},
        {MouseMode::AnyMotion1003, MouseMode::Sgr1006, false, std::nullopt,
         MouseMode::Sgr1006},
        {MouseMode::AnyMotion1003, MouseMode::ButtonEvent1002, false,
         std::nullopt, MouseMode::Sgr1006},
        {MouseMode::AnyMotion1003, MouseMode::X10, false, std::nullopt,
         MouseMode::X10},
        {MouseMode::ButtonEvent1002, MouseMode::AnyMotion1003, false,
         std::nullopt, MouseMode::ButtonEvent1002},
        {MouseMode::Pixel1016, MouseMode::Sgr1006, false, std::nullopt,
         MouseMode::Sgr1006},
        {MouseMode::Pixel1016, MouseMode::AnyMotion1003, false, std::nullopt,
         MouseMode::AnyMotion1003},
        {MouseMode::Pixel1016, MouseMode::Pixel1016, false, std::nullopt,
         MouseMode::Sgr1006},
        {MouseMode::Pixel1016, MouseMode::Pixel1016, true, std::nullopt,
         MouseMode::Sgr1006},
        {MouseMode::X10, MouseMode::Sgr1006, false, std::nullopt,
         MouseMode::Sgr1006},
        {MouseMode::Sgr1006, MouseMode::X10, false, std::nullopt,
         MouseMode::X10},
    };
    int index = 0;
    for (const LadderCase& c : cases) {
        AnsiVtBackend::Config config;
        EnvHints env;
        env.term = "unverified-terminal";
        env.lang = "C.UTF-8";
        config.environment = env;
        config.probe_results.enabled = true;
        config.probe_results.in_band_resize = c.in_band_resize;
        if (c.pixel_size.has_value()) {
            config.probe_results.pixel_size = *c.pixel_size;
        }
        BackendFixture fixture(config);
        if (c.affirmed != MouseMode::None) {
            fixture.terminal->terminfo.mouse_mode = c.affirmed;
        }
        const CapabilityProfile& profile = fixture.backend->initialize();
        ASSERT_EQ(profile.input.mouse, c.affirmed) << "case " << index;
        const InputModes effective =
            fixture.backend->set_input_modes(with_mouse(c.requested));
        EXPECT_EQ(effective.mouse, c.expected) << "case " << index;
        ++index;
    }
}

TEST(AnsiVtBackend, NewMouseModeEnableChainsAreExactAndOrdered) {
    // AVUI-BCK-015: each new mode writes its exact enable chain after the
    // ordered full-disable prefix, and the disable prefix carries ?1016l.
    struct ChainCase {
        MouseMode mode;
        const char* chain;
    };
    const std::vector<ChainCase> chains{
        {MouseMode::ButtonEvent1002, "\x1b[?1000h\x1b[?1002h\x1b[?1006h"},
        {MouseMode::AnyMotion1003,
         "\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h"},
        {MouseMode::Pixel1016,
         "\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1006h\x1b[?1016h"},
    };
    for (const ChainCase& c : chains) {
        AnsiVtBackend::Config config = pixel_affirming_config();
        BackendFixture fixture(config);
        fixture.terminal->terminfo.mouse_mode = c.mode;
        fixture.backend->initialize();
        const InputModes effective =
            fixture.backend->set_input_modes(with_mouse(c.mode));
        EXPECT_EQ(effective.mouse, c.mode);
        // Startup, the ?2048h enable (in-band affirmed), the mode write.
        ASSERT_EQ(fixture.terminal->writes.size(), 3u);
        EXPECT_EQ(fixture.terminal->writes.back(),
                  std::string(kMouseDisableAll) + c.chain);
        EXPECT_EQ(fixture.terminal->native_mouse, c.mode);
        EXPECT_FALSE(fixture.terminal->native_focus_events);
    }
}

TEST(AnsiVtBackend, TeardownDisables1016AndModeReportsIdempotently) {
    // AVUI-BCK-018/AVUI-BCK-019: ?1016l and ?2048l ride the ordered teardown; a second
    // shutdown writes nothing new (idempotent).
    BackendFixture fixture;
    fixture.backend->initialize();
    fixture.backend->shutdown();
    ASSERT_GE(fixture.terminal->writes.size(), 3u);
    const std::string leave =
        fixture.terminal->writes[1] + fixture.terminal->writes[2];
    EXPECT_NE(leave.find(kMouseDisableAll), std::string::npos);
    EXPECT_NE(leave.find("\x1b[?2026l\x1b[?2048l"), std::string::npos);
    EXPECT_LT(leave.find("\x1b[?1016l"), leave.find("\x1b[?2026l"));
    const std::size_t writes = fixture.terminal->writes.size();
    fixture.backend->shutdown();
    EXPECT_EQ(fixture.terminal->writes.size(), writes);
}

TEST(AnsiVtBackend, PixelMouseDecodesClampedCoordinatesOverPoll) {
    // BCK-019 acceptance: pixel coordinates decode on poll with sub-cell
    // geometry clamped to the reported size.
    AnsiVtBackend::Config config = pixel_affirming_config();
    BackendFixture fixture(config);
    fixture.terminal->reported_size = Size{80, 24};
    fixture.terminal->terminfo.mouse_mode = MouseMode::Pixel1016;
    fixture.backend->initialize();
    ASSERT_EQ(
        fixture.backend->set_input_modes(with_mouse(MouseMode::Pixel1016))
            .mouse,
        MouseMode::Pixel1016);
    fixture.terminal->reads.push_back(ReadResult{
        ReadStatus::Data,
        "\x1b[<0;400;300M\x1b[<0;801;601M\x1b[<35;1;1M"});
    const auto pressed = fixture.backend->poll_event();
    ASSERT_TRUE(pressed.has_value());
    EXPECT_EQ(pressed->type, "input.mouse.pressed");
    EXPECT_EQ(pressed->payload["x"], 39);
    EXPECT_EQ(pressed->payload["y"], 11);
    EXPECT_EQ(pressed->payload["pixel"]["x"], 399);
    EXPECT_EQ(pressed->payload["pixel"]["y"], 299);
    const auto clamped = fixture.backend->poll_event();
    ASSERT_TRUE(clamped.has_value());
    EXPECT_EQ(clamped->type, "input.mouse.pressed");
    EXPECT_EQ(clamped->payload["x"], 79);
    EXPECT_EQ(clamped->payload["y"], 23);
    EXPECT_EQ(clamped->payload["pixel"]["x"], 799);
    EXPECT_EQ(clamped->payload["pixel"]["y"], 599);
    const auto moved = fixture.backend->poll_event();
    ASSERT_TRUE(moved.has_value());
    EXPECT_EQ(moved->type, "input.mouse.moved");
    EXPECT_EQ(moved->payload["pixel"]["x"], 0);
    EXPECT_EQ(moved->payload["pixel"]["y"], 0);

    // A pixel-ignoring downgrade: without affirmed pixel geometry the same
    // bytes decode as plain cell coordinates (BCK-019 degradation, no
    // error).
    BackendFixture sgr;
    sgr.terminal->reported_size = Size{80, 24};
    sgr.terminal->terminfo.mouse_mode = MouseMode::Sgr1006;
    sgr.backend->initialize();
    ASSERT_EQ(sgr.backend->set_input_modes(with_mouse(MouseMode::Sgr1006))
                  .mouse,
              MouseMode::Sgr1006);
    sgr.terminal->reads.push_back(
        ReadResult{ReadStatus::Data, "\x1b[<0;400;300M"});
    const auto cell_only = sgr.backend->poll_event();
    ASSERT_TRUE(cell_only.has_value());
    EXPECT_EQ(cell_only->type, "input.mouse.pressed");
    EXPECT_EQ(cell_only->payload["x"], 399);
    EXPECT_EQ(cell_only->payload["y"], 299);
    EXPECT_FALSE(cell_only->payload.contains("pixel"));
}

TEST(AnsiVtBackend, MotionFloodCoalescesUnderInputEventCapacity) {
    // BCK-015 acceptance: a motion flood coalesces to one moved event per
    // contiguous run; alternating press/release events fill the bounded
    // queue and drop past the capacity instead of growing.
    BackendFixture fixture;
    fixture.backend->initialize();
    EXPECT_EQ(
        fixture.backend->set_input_modes(with_mouse(MouseMode::AnyMotion1003))
            .mouse,
        MouseMode::Sgr1006); // unaffirmed: clamped (BCK-015)
    std::string flood;
    for (int index = 0; index < 200; ++index) {
        flood += "\x1b[<35;" + std::to_string(index % 80 + 1) + ";" +
                 std::to_string(index % 24 + 1) + "M";
    }
    ASSERT_LE(flood.size(), 4096u);
    fixture.terminal->reads.push_back(ReadResult{ReadStatus::Data, flood});
    const auto first = fixture.backend->poll_event();
    ASSERT_TRUE(first.has_value());
    EXPECT_EQ(first->type, "input.mouse.moved");
    EXPECT_FALSE(fixture.backend->poll_event().has_value());
    EXPECT_EQ(fixture.backend->pending_events(), 0u);

    AnsiVtBackend::Config bounded_config;
    bounded_config.max_pending_events = 8;
    BackendFixture bounded(bounded_config);
    bounded.backend->initialize();
    bounded.backend->set_input_modes(with_mouse(MouseMode::AnyMotion1003));
    std::string pairs;
    for (int n = 1; n <= 40; ++n) {
        pairs +=
            "\x1b[<0;" + std::to_string(n) + ";" + std::to_string(n) + "M";
        pairs +=
            "\x1b[<0;" + std::to_string(n) + ";" + std::to_string(n) + "m";
    }
    bounded.terminal->reads.push_back(ReadResult{ReadStatus::Data, pairs});
    bounded.backend->poll_event();
    EXPECT_EQ(bounded.backend->pending_events(), 7u);
    EXPECT_EQ(bounded.backend->input_events_dropped(), 72u);
}

TEST(AnsiVtBackend, LiveModeProbesAssertExactQueryBytesAndParseReplies) {
    // BCK-017/018: the mode-query block rides the width probe; exact
    // DECRQM replies and the window report land in size_capabilities.
    AnsiVtBackend::Config config;
    config.enable_active_probes = true;
    config.enable_probe_cache = false;
    config.probe_timeout_ms = 73;
    BackendFixture fixture(config);
    fixture.terminal->reads.push_back(ReadResult{
        ReadStatus::Data,
        "\x1b[?1;2c\x1bP>|kitty(0.42)\x1b\\"
        "\x1b[1;3R\x1b[1;4R\x1b[?2026;1$y\x1b[?2048;0$y"
        "\x1b[48;24;80;600;800t\x1b[?1u"});
    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_EQ(profile.discovery.probes,
              (std::vector<std::string>{"da1", "xtversion", "width",
                                        "kitty-keyboard", "modes"}));
    EXPECT_EQ(profile.terminal.program, "kitty(0.42)");
    EXPECT_EQ(profile.input.keyboard_protocol, KeyboardProtocol::Kitty);
    EXPECT_TRUE(profile.output.synchronized_output);
    EXPECT_FALSE(profile.size_capabilities.in_band_resize);
    ASSERT_TRUE(profile.size_capabilities.pixel_size.has_value());
    EXPECT_EQ(profile.size_capabilities.pixel_size->width, 800);
    EXPECT_EQ(profile.size_capabilities.pixel_size->height, 600);
    ASSERT_EQ(fixture.terminal->writes.size(), 2u); // query, startup
    EXPECT_EQ(
        fixture.terminal->writes[0],
        "\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m\x1b[c\x1b[>q"
        "\x1b" "7\x1b[1;1H😀\x1b[6n¡\x1b[6n\x1b" "8"
        "\x1b[?2026$p\x1b[?2048$p"
        "\x1b[?u");
    EXPECT_EQ(fixture.terminal->writes[1],
             "\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m");
    EXPECT_EQ(fixture.terminal->last_wait_timeout_ms, 73);
}

TEST(AnsiVtBackend, ModeReplyOutranksMarkerAndMarkerStaysFallback) {
    // AVUI-BCK-017: the DECRQM reply is authoritative in either arrival order;
    // without one, the marker inference still fills the gap.
    const auto probe = [](const char* reply) {
        FakeTerminal terminal;
        VirtualClock clock;
        terminal.reads.push_back(ReadResult{ReadStatus::Data, reply});
        return run_active_probes(terminal, clock, 73, false, true);
    };
    const ProbeRun denied =
        probe("\x1bP>|kitty(0.42)\x1b\\\x1b[?2026;0$y");
    ASSERT_TRUE(denied.results.synchronized_output.has_value());
    EXPECT_FALSE(*denied.results.synchronized_output);
    const ProbeRun denied_first =
        probe("\x1b[?2026;4$y\x1bP>|kitty(0.42)\x1b\\");
    ASSERT_TRUE(denied_first.results.synchronized_output.has_value());
    EXPECT_FALSE(*denied_first.results.synchronized_output);
    const ProbeRun fallback = probe("\x1bP>|kitty(0.42)\x1b\\");
    ASSERT_TRUE(fallback.results.synchronized_output.has_value());
    EXPECT_TRUE(*fallback.results.synchronized_output);
    const ProbeRun affirmed = probe("\x1b[?2026;1$y");
    ASSERT_TRUE(affirmed.results.synchronized_output.has_value());
    EXPECT_TRUE(*affirmed.results.synchronized_output);
    EXPECT_EQ(affirmed.results.completed,
              (std::vector<std::string>{"modes"}));
}

TEST(AnsiVtBackend, ModeProbeNearMissRepliesStayUserInput) {
    // AVUI-BCK-017/AVUI-BCK-018: only exact replies count; near-misses stay user input
    // and never mark the probe completed.
    const std::string malformed =
        "\x1b[?2025;1$y"
        "\x1b[?2026;$y"
        "\x1b[48;24;80;600t"
        "\x1b[49;24;80;600;800t"
        "\x1b[48;0;80;600;800t"
        "\x1b[48;24;80;600;800;1t";
    FakeTerminal terminal;
    VirtualClock clock;
    terminal.reads.push_back(ReadResult{ReadStatus::Data, malformed});
    const ProbeRun run = run_active_probes(terminal, clock, 73, false, true);
    EXPECT_TRUE(run.results.completed.empty());
    EXPECT_EQ(run.preserved_input, malformed);
    EXPECT_FALSE(run.results.in_band_resize.has_value());
    EXPECT_FALSE(run.results.pixel_size.has_value());
}

TEST(AnsiVtBackend, AppleTerminalSuppressesTheModeProbeQueries) {
    // AVUI-BCK-017: Apple_Terminal never receives the mode-query block; the
    // wire bytes stay exactly the pre-existing query.
    AnsiVtBackend::Config config;
    config.enable_active_probes = true;
    config.enable_probe_cache = false;
    config.probe_timeout_ms = 50;
    EnvHints env;
    env.term = "xterm-256color";
    env.lang = "C.UTF-8";
    env.term_program = "Apple_Terminal";
    config.environment = env;
    BackendFixture fixture(config);
    const CapabilityProfile& profile = fixture.backend->initialize();
    ASSERT_EQ(fixture.terminal->writes.size(), 2u); // query, startup
    EXPECT_EQ(
        fixture.terminal->writes[0],
        "\x1b[?1049h\x1b[?7l\x1b[?25l\x1b[0m\x1b[c\x1b[>q"
        "\x1b" "7\x1b[1;1H😀\x1b[6n¡\x1b[6n\x1b" "8"
        "\x1b[?u");
    EXPECT_EQ(std::find(profile.discovery.probes.begin(),
                      profile.discovery.probes.end(), "modes"),
             profile.discovery.probes.end());
    EXPECT_FALSE(profile.size_capabilities.in_band_resize);
    EXPECT_FALSE(profile.size_capabilities.pixel_size.has_value());

    EnvHints kitty_env = env;
    kitty_env.term_program = "kitty";
    AnsiVtBackend::Config control_config = config;
    control_config.environment = kitty_env;
    BackendFixture control(control_config);
    control.backend->initialize();
    EXPECT_NE(control.terminal->writes[0].find("\x1b[?2026$p"),
              std::string::npos);
}

TEST(AnsiVtBackend, ProbeTimeoutIsBoundedToThe100msBudget) {
    // BCK-017: the probe timeout may not exceed the 100 ms budget, in
    // config validation and in the probe runner alike.
    AnsiVtBackend::Config config;
    config.enable_active_probes = true;
    config.probe_timeout_ms = CapabilityProfile::kProbeTimeoutMs + 1;
    BackendFixture fixture(config);
    EXPECT_THROW(fixture.backend->initialize(), BackendError);
    EXPECT_TRUE(fixture.terminal->writes.empty());

    FakeTerminal terminal;
    VirtualClock clock;
    EXPECT_THROW(run_active_probes(terminal, clock,
                                   CapabilityProfile::kProbeTimeoutMs + 1,
                                   true, true),
                 std::invalid_argument);
    EXPECT_THROW(run_active_probes(terminal, clock, 0, true, true),
                 std::invalid_argument);
}

TEST(AnsiVtBackend, ProbeCacheRoundTripsSizeCapabilitiesAndModes) {
    TempDirectory temp;
    const std::filesystem::path cache = temp.path() / "probes.json";
    ActiveProbeResults results;
    results.enabled = true;
    results.completed = {"da1", "modes"};
    results.in_band_resize = true;
    results.pixel_size = PixelSize{1920, 1080};
    store_probe_cache(cache, "xterm-256color", results);
    const auto loaded = load_probe_cache(cache, "xterm-256color");
    ASSERT_TRUE(loaded.has_value());
    EXPECT_TRUE(loaded->cached);
    EXPECT_EQ(loaded->completed,
              (std::vector<std::string>{"da1", "modes"}));
    ASSERT_TRUE(loaded->in_band_resize.has_value());
    EXPECT_TRUE(*loaded->in_band_resize);
    ASSERT_TRUE(loaded->pixel_size.has_value());
    EXPECT_EQ(loaded->pixel_size->width, 1920);
    EXPECT_EQ(loaded->pixel_size->height, 1080);
}

Cell scalar_cell(std::string grapheme) {
    Cell cell;
    cell.grapheme = std::move(grapheme);
    return cell;
}

// Covers AVUI-BCK-004: plain_text() mirrors the last successfully
// flushed frame with HeadlessBackend semantics (trailing-space trim or
// preserve, wide continuation cells skipped, '\n'-joined rows, no
// trailing newline). Byte-parity twin of
// test_plain_text_mirrors_last_flushed_frame in
// python/tests/test_backend_ansi_vt.py.
TEST(AnsiVtBackend, PlainTextMirrorsLastFlushedFrame) {
    BackendFixture fixture;
    fixture.backend->initialize();
    EXPECT_EQ(fixture.backend->plain_text(), "\n\n\n\n"); // 5 blank rows

    fixture.backend->begin_transaction();
    fixture.backend->write_run(
        Point{1, 0}, Style{},
        {scalar_cell("a"), scalar_cell("b"), scalar_cell("c")});
    fixture.backend->write_run(
        Point{0, 1}, Style{},
        {Cell::wide_lead("漢"), Cell::wide_continuation(), scalar_cell("x")});
    ASSERT_TRUE(fixture.backend->commit());
    EXPECT_EQ(fixture.backend->plain_text(), " abc\n漢x\n\n\n");
    const std::string preserved =
        fixture.backend->plain_text(AnsiVtBackend::TrailingSpacePolicy::Preserve);
    EXPECT_EQ(preserved,
              " abc" + std::string(16, ' ') + "\n漢x" + std::string(17, ' ') +
                  "\n" + std::string(20, ' ') + "\n" + std::string(20, ' ') +
                  "\n" + std::string(20, ' '));

    // A refused flush leaves the mirror on the last good frame; the retry
    // then advances it.
    fixture.terminal->write_actions.push_back(
        FakeTerminal::WriteAction::WouldBlock);
    fixture.backend->begin_transaction();
    fixture.backend->write_run(
        Point{0, 2}, Style{}, {scalar_cell("z"), scalar_cell("z")});
    EXPECT_FALSE(fixture.backend->commit());
    EXPECT_EQ(fixture.backend->plain_text(), " abc\n漢x\n\n\n");
    fixture.backend->begin_transaction();
    fixture.backend->write_run(
        Point{0, 2}, Style{}, {scalar_cell("z"), scalar_cell("z")});
    ASSERT_TRUE(fixture.backend->commit());
    EXPECT_EQ(fixture.backend->plain_text(), " abc\n漢x\nzz\n\n");

    // A resize settle blanks the mirror until the next full frame.
    BackendFixture resized;
    resized.backend->initialize();
    resized.backend->begin_transaction();
    resized.backend->write_run(Point{0, 0}, Style{}, {scalar_cell("k")});
    ASSERT_TRUE(resized.backend->commit());
    resized.terminal->reported_size = Size{30, 8};
    resized.terminal->resize_notifications = 1;
    EXPECT_FALSE(resized.backend->poll_event().has_value());
    resized.clock.advance_ms(kResizeDebounceMs - 1);
    EXPECT_FALSE(resized.backend->poll_event().has_value());
    resized.clock.advance_ms(1);
    const auto event = resized.backend->poll_event();
    ASSERT_TRUE(event.has_value());
    EXPECT_EQ(event->type, "view.resized");
    EXPECT_EQ(resized.backend->plain_text(), "\n\n\n\n\n\n\n");
}

TEST(AnsiVtBackend, PlainTextStartsEmptyBeforeInitialize) {
    BackendFixture fixture; // never initialized
    EXPECT_EQ(fixture.backend->plain_text(), "");
}

// Covers AVUI-REN-002: the OSC 8 id rides the run style; an unusable
// id drops alone and the URI stays live. Byte-parity twin of
// test_hyperlink_id_rides_style_span_and_invalid_ids_drop_alone in
// python/tests/test_backend_ansi_vt.py (synchronized output stays off).
TEST(AnsiVtBackend, HyperlinkIdRidesStyleSpanAndInvalidIdsDropAlone) {
    AnsiVtBackend::Config config;
    config.probe_results.enabled = true;
    config.probe_results.hyperlinks = true;
    BackendFixture fixture(config);
    fixture.backend->initialize();

    Style linked;
    linked.link = Hyperlink("https://example/target", "id-42");
    Cell x;
    x.grapheme = "X";
    x.link = "https://example/target";
    fixture.backend->begin_transaction();
    fixture.backend->write_run(Point{0, 0}, linked, {x});
    ASSERT_TRUE(fixture.backend->commit());
    ASSERT_EQ(fixture.terminal->writes.size(), 2u);
    EXPECT_EQ(fixture.terminal->writes[1],
              "\x1b[1;1H\x1b[0m"
              "\x1b]8;id=id-42;https://example/target\x1b\\X\x1b]8;;\x1b\\"
              "\x1b[?25l");
    EXPECT_EQ(fixture.backend->hyperlinks_dropped(), 0u);

    Style bad;
    bad.link = Hyperlink("https://example/bad", "bad\x7f id");
    Cell w;
    w.grapheme = "W";
    w.link = "https://example/bad";
    fixture.backend->begin_transaction();
    fixture.backend->write_run(Point{0, 1}, bad, {w});
    ASSERT_TRUE(fixture.backend->commit());
    ASSERT_EQ(fixture.terminal->writes.size(), 3u);
    EXPECT_EQ(fixture.terminal->writes[2],
              "\x1b[2;1H\x1b[0m"
              "\x1b]8;;https://example/bad\x1b\\W\x1b]8;;\x1b\\"
              "\x1b[?25l");
    EXPECT_EQ(fixture.backend->hyperlinks_dropped(), 1u);

    // A style-span link without a per-cell URI never opens OSC 8.
    Style style_only;
    style_only.link = Hyperlink("https://example/nope");
    fixture.backend->begin_transaction();
    fixture.backend->write_run(Point{0, 2}, style_only,
                                {scalar_cell("N")});
    ASSERT_TRUE(fixture.backend->commit());
    ASSERT_EQ(fixture.terminal->writes.size(), 4u);
    EXPECT_EQ(fixture.terminal->writes[3].find("\x1b]8;"),
              std::string::npos);
}

// Covers AVUI-BCK-004: the public in-memory transport captures bytes,
// enforces its bound all-or-nothing, and drives the backend end to
// end. Byte-parity twin of
// test_memory_transport_captures_bounds_and_drives_the_backend in
// python/tests/test_backend_ansi_vt.py.
TEST(AnsiVtBackend, MemoryTransportCapturesBoundsAndDrivesTheBackend) {
    MemoryTransport bound{
        MemoryTransportConfig{Size{10, 2}, 8, "memory-test"}};
    EXPECT_EQ(bound.query_size(), (Size{10, 2}));
    EXPECT_EQ(bound.backend_name(), "memory-test");
    EXPECT_EQ(bound.read(16).status, ReadStatus::EndOfInput);
    EXPECT_TRUE(bound.write_all("12345"));
    EXPECT_TRUE(bound.write_all("678")); // exactly at the bound
    EXPECT_FALSE(bound.write_all("9")); // refused whole
    EXPECT_EQ(bound.captured(), "12345678");
    EXPECT_EQ(bound.writes_refused(), 1u);
    EXPECT_EQ(bound.take(), "12345678");
    EXPECT_TRUE(bound.captured().empty());

    MemoryTransportConfig zero_capacity;
    zero_capacity.size = Size{10, 2};
    zero_capacity.capacity_bytes = 0;
    zero_capacity.backend_name = "x";
    EXPECT_THROW(MemoryTransport invalid(zero_capacity),
                std::invalid_argument);

    auto owned = make_memory_transport();
    auto* memory = static_cast<MemoryTransport*>(owned.get());
    AnsiVtBackend::Config config;
    EnvHints env;
    env.term = "xterm-256color";
    env.colorterm = "truecolor";
    config.environment = env;
    VirtualClock clock;
    std::uint64_t seq = 0;
    AnsiVtBackend backend(std::move(owned), clock, [&seq] { return ++seq; },
                          std::move(config));
    const CapabilityProfile& discovered = backend.initialize();
    EXPECT_TRUE(discovered.output.cursor_control);
    EXPECT_TRUE(discovered.output.hyperlinks);
    backend.begin_transaction();
    backend.write_run(Point{0, 0}, Style{},
                       {scalar_cell("h"), scalar_cell("i")});
    ASSERT_TRUE(backend.commit());
    EXPECT_NE(memory->take().find("hi"), std::string::npos);
    backend.shutdown();
    EXPECT_FALSE(memory->take().empty());
}

} // namespace
} // namespace avui::backend::ansi_vt
