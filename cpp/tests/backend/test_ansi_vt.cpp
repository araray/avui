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
              "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l"
              "\x1b[?1000h\x1b[?1006h\x1b[>1u");

    EXPECT_EQ(fixture.backend->set_input_modes(InputModes{}), InputModes{});
    EXPECT_EQ(fixture.terminal->native_mode_changes, 2u);
    EXPECT_FALSE(fixture.terminal->native_focus_events);
    EXPECT_EQ(fixture.terminal->native_mouse, MouseMode::None);
    ASSERT_EQ(fixture.terminal->writes.size(), 3u);
    EXPECT_EQ(fixture.terminal->writes[2],
              "\x1b[?2004l\x1b[?1004l"
              "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[<u");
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

} // namespace
} // namespace avui::backend::ansi_vt
