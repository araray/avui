#include <gtest/gtest.h>

#include <algorithm>
#include <cstdint>
#include <deque>
#include <memory>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include <avui/backend/headless.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/session.hpp>

#include "windows_legacy.hpp"
#include "windows_tiered.hpp"

namespace avui::backend::ansi_vt {
namespace {

struct CapturedLegacyFrame {
    Size size;
    std::vector<LegacyConsoleCell> cells;
    std::optional<Cursor> cursor;
    std::optional<std::string> title;
};

class FakeLegacyTransport final : public LegacyConsoleTransport {
public:
    void acquire() override {
        acquired_ = true;
        operations.push_back("acquire");
    }
    void restore_input() noexcept override {
        operations.push_back("restore_input");
    }
    void release() noexcept override {
        acquired_ = false;
        operations.push_back("release");
    }
    bool acquired() const noexcept override { return acquired_; }

    Size query_size() const override { return reported_size; }
    std::uint8_t default_foreground() const noexcept override {
        return default_fg;
    }
    std::uint8_t default_background() const noexcept override {
        return default_bg;
    }

    ReadResult read(std::size_t) override {
        if (reads.empty()) {
            return ReadResult{};
        }
        ReadResult result = std::move(reads.front());
        reads.pop_front();
        return result;
    }
    bool wait_for_activity(std::int64_t timeout_ms) override {
        last_wait_ms = timeout_ms;
        return wait_ready;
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
        native_focus = focus_events;
        native_mouse = mouse;
        ++mode_changes;
    }
    std::uint64_t input_bytes_dropped() const noexcept override {
        return dropped_bytes;
    }

    bool write_frame(Size size, const std::vector<LegacyConsoleCell>& cells,
                     const std::optional<Cursor>& cursor,
                     const std::optional<std::string>& title) override {
        attempts.push_back(CapturedLegacyFrame{size, cells, cursor, title});
        if (!write_results.empty()) {
            const bool result = write_results.front();
            write_results.pop_front();
            if (!result) {
                return false;
            }
        }
        successful.push_back(attempts.back());
        return true;
    }

    bool acquired_ = false;
    Size reported_size{6, 2};
    std::uint8_t default_fg = 7;
    std::uint8_t default_bg = 0;
    std::deque<ReadResult> reads;
    std::deque<bool> write_results;
    std::vector<CapturedLegacyFrame> attempts;
    std::vector<CapturedLegacyFrame> successful;
    std::vector<std::string> operations;
    std::size_t resize_notifications = 0;
    std::deque<TerminalControl> control_notifications;
    std::size_t mode_changes = 0;
    std::int64_t last_wait_ms = -1;
    std::uint64_t dropped_bytes = 0;
    bool wait_ready = false;
    bool native_focus = false;
    MouseMode native_mouse = MouseMode::None;
};

struct LegacyFixture {
    explicit LegacyFixture(LegacyWindowsConsoleBackend::Config config =
                               LegacyWindowsConsoleBackend::Config{}) {
        auto transport = std::make_unique<FakeLegacyTransport>();
        terminal = transport.get();
        backend = std::make_unique<LegacyWindowsConsoleBackend>(
            std::move(transport), clock, [this] { return ++sequence; },
            std::move(config));
    }

    VirtualClock clock;
    std::uint64_t sequence = 0;
    FakeLegacyTransport* terminal = nullptr;
    std::unique_ptr<LegacyWindowsConsoleBackend> backend;
};

class LegacyRuntimeRoot final : public render::Paintable {
public:
    Size measure(Size available) override { return available; }
    void arrange(Rect final_rect) override { rect_ = final_rect; }
    void paint(Painter& painter) const override {
        painter.write_text(rect_.origin, "R", Style{});
    }

private:
    Rect rect_;
};

TEST(LegacyWindowsConsoleBackend, PublishesHonestReducedCapabilitiesAndModes) {
    LegacyWindowsConsoleBackend::Config config;
    config.environment = EnvHints{};
    config.color_level_override = ColorLevel::TrueColor;
    LegacyFixture fixture(config);

    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_EQ(profile.backend.name, "windows-console-legacy");
    EXPECT_EQ(profile.color.level, ColorLevel::Colors16);
    EXPECT_TRUE(profile.attributes.bold);
    EXPECT_TRUE(profile.attributes.reverse);
    EXPECT_FALSE(profile.attributes.dim);
    EXPECT_FALSE(profile.attributes.underline);
    EXPECT_FALSE(profile.unicode.utf8);
    EXPECT_FALSE(profile.unicode.emoji_wide);
    EXPECT_EQ(profile.input.mouse, MouseMode::Sgr1006);
    EXPECT_FALSE(profile.input.focus_events);
    EXPECT_FALSE(profile.input.bracketed_paste);
    EXPECT_EQ(profile.input.keyboard_protocol, KeyboardProtocol::Legacy);
    EXPECT_TRUE(profile.output.cursor_control);
    EXPECT_FALSE(profile.output.cursor_shape);
    EXPECT_TRUE(profile.output.title);
    EXPECT_FALSE(profile.output.hyperlinks);
    EXPECT_FALSE(profile.output.synchronized_output);
    EXPECT_EQ(profile.terminal.cache_key, "windows-console-legacy");
    EXPECT_EQ(profile.discovery.sources,
              (std::vector<std::string>{"windows-console", "override"}));

    InputModes requested{true, true, MouseMode::X10, true};
    const InputModes effective = fixture.backend->set_input_modes(requested);
    EXPECT_FALSE(effective.bracketed_paste);
    EXPECT_FALSE(effective.focus_events);
    EXPECT_EQ(effective.mouse, MouseMode::Sgr1006);
    EXPECT_FALSE(effective.keyboard_enhancement);
    EXPECT_FALSE(fixture.terminal->native_focus);
    EXPECT_EQ(fixture.terminal->native_mouse, MouseMode::Sgr1006);
    EXPECT_EQ(fixture.terminal->mode_changes, 1u);
}

TEST(LegacyWindowsConsoleBackend, FlushesSemanticFrameWithReducedStyleAndText) {
    LegacyWindowsConsoleBackend::Config config;
    config.environment = EnvHints{};
    LegacyFixture fixture(config);
    fixture.backend->initialize();

    Style style;
    style.fg = Color::named(1);
    style.bg = Color::named(2);
    style.attrs = Attr::Bold | Attr::Reverse;
    Cell linked;
    linked.grapheme = "A";
    linked.link = "https://example.invalid";
    Cell combined;
    combined.grapheme = "e\u0301";

    fixture.backend->set_title("legacy\nconsole");
    fixture.backend->begin_transaction();
    fixture.backend->write_run(
        Point{0, 0}, style,
        {linked, Cell::wide_lead("界"), Cell::wide_continuation(), combined});
    Style clear_style;
    clear_style.fg = Color::named(3);
    clear_style.bg = Color::named(4);
    fixture.backend->clear_region(Rect{4, 0, 1, 1}, clear_style);
    Cursor cursor;
    cursor.at = Point{3, 1};
    cursor.shape = CursorShape::Bar;
    cursor.visible = true;
    fixture.backend->set_cursor(cursor);
    ASSERT_TRUE(fixture.backend->commit());

    ASSERT_EQ(fixture.terminal->successful.size(), 1u);
    const CapturedLegacyFrame& frame = fixture.terminal->successful.front();
    EXPECT_EQ(frame.size, (Size{6, 2}));
    ASSERT_EQ(frame.cells.size(), 12u);
    EXPECT_EQ(frame.cells[0], (LegacyConsoleCell{u'A', 2, 9}));
    EXPECT_EQ(frame.cells[1], (LegacyConsoleCell{u'界', 2, 9}));
    EXPECT_EQ(frame.cells[2], (LegacyConsoleCell{u' ', 2, 9}));
    EXPECT_EQ(frame.cells[3], (LegacyConsoleCell{u'\uFFFD', 2, 9}));
    EXPECT_EQ(frame.cells[4], (LegacyConsoleCell{u' ', 3, 4}));
    ASSERT_TRUE(frame.cursor.has_value());
    EXPECT_EQ(frame.cursor->at, (Point{3, 1}));
    EXPECT_EQ(frame.title, std::optional<std::string>("legacy console"));
    EXPECT_EQ(fixture.backend->hyperlinks_dropped(), 1u);
    EXPECT_EQ(fixture.backend->glyphs_replaced(), 1u);
    EXPECT_EQ(fixture.backend->commits_succeeded(), 1u);
}

TEST(LegacyWindowsConsoleBackend, RecoverableCommitNeverAdvancesShadow) {
    LegacyWindowsConsoleBackend::Config config;
    config.environment = EnvHints{};
    LegacyFixture fixture(config);
    fixture.backend->initialize();

    fixture.backend->begin_transaction();
    fixture.backend->write_run(Point{0, 0}, Style{}, {Cell{}});
    ASSERT_TRUE(fixture.backend->commit());

    Cell changed;
    changed.grapheme = "X";
    fixture.terminal->write_results.push_back(false);
    fixture.backend->begin_transaction();
    fixture.backend->write_run(Point{0, 0}, Style{}, {changed});
    EXPECT_FALSE(fixture.backend->commit());

    fixture.backend->begin_transaction();
    ASSERT_TRUE(fixture.backend->commit());
    ASSERT_EQ(fixture.terminal->attempts.size(), 3u);
    EXPECT_EQ(fixture.terminal->attempts[1].cells[0].glyph, u'X');
    EXPECT_EQ(fixture.terminal->attempts[2].cells[0].glyph, u' ');
    EXPECT_EQ(fixture.backend->commits_attempted(), 3u);
    EXPECT_EQ(fixture.backend->commits_succeeded(), 2u);
}

TEST(LegacyWindowsConsoleBackend, InputResizeBoundsAndRestorationAreExact) {
    LegacyWindowsConsoleBackend::Config config;
    config.environment = EnvHints{};
    LegacyFixture fixture(config);
    fixture.backend->initialize();
    fixture.terminal->dropped_bytes = 9;
    fixture.terminal->reads.push_back(ReadResult{ReadStatus::Data, "a\x1b[A"});

    const auto text = fixture.backend->poll_event();
    ASSERT_TRUE(text.has_value());
    EXPECT_EQ(text->type, "input.text");
    const auto key = fixture.backend->poll_event();
    ASSERT_TRUE(key.has_value());
    EXPECT_EQ(key->payload["key"], "Up");
    EXPECT_EQ(fixture.backend->input_bytes_dropped(), 9u);

    fixture.terminal->reported_size = Size{9, 4};
    fixture.terminal->resize_notifications = 1;
    EXPECT_FALSE(fixture.backend->poll_event().has_value());
    fixture.clock.advance_ms(kResizeDebounceMs);
    const auto resized = fixture.backend->poll_event();
    ASSERT_TRUE(resized.has_value());
    EXPECT_EQ(resized->type, "view.resized");
    EXPECT_EQ(resized->payload["new"]["width"], 9);
    EXPECT_EQ(fixture.backend->size(), (Size{9, 4}));

    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::Data, "\x1b"});
    EXPECT_FALSE(fixture.backend->poll_event().has_value());

    fixture.backend->shutdown();
    EXPECT_EQ(
        fixture.terminal->operations,
        (std::vector<std::string>{"acquire", "restore_input", "release"}));
    EXPECT_EQ(fixture.backend->initialize().size, (Size{9, 4}));
    fixture.terminal->reads.push_back(
        ReadResult{ReadStatus::Data, "x"});
    const auto resumed = fixture.backend->poll_event();
    ASSERT_TRUE(resumed.has_value());
    EXPECT_EQ(resumed->type, "input.text");
    EXPECT_EQ(resumed->payload["text"], "x");
    fixture.backend->shutdown();
    EXPECT_EQ(std::count(fixture.terminal->operations.begin(),
                         fixture.terminal->operations.end(), "acquire"),
              2);

    LegacyWindowsConsoleBackend::Config bounded_config;
    bounded_config.environment = EnvHints{};
    bounded_config.max_transaction_bytes = 1;
    LegacyFixture bounded(bounded_config);
    EXPECT_THROW(bounded.backend->initialize(), BackendError);
    EXPECT_EQ(
        bounded.terminal->operations,
        (std::vector<std::string>{"acquire", "restore_input", "release"}));
}

TEST(LegacyWindowsConsoleBackend, ControlNotificationsCannotTearFrameTransaction) {
    LegacyWindowsConsoleBackend::Config config;
    config.environment = EnvHints{};
    LegacyFixture fixture(config);
    fixture.backend->initialize();
    fixture.terminal->control_notifications.push_back(
        TerminalControl::Interrupt);

    fixture.backend->begin_transaction();
    const auto interrupted = fixture.backend->poll_event();
    ASSERT_TRUE(interrupted.has_value());
    EXPECT_EQ(interrupted->payload["key"], "Ctrl+C");
    EXPECT_TRUE(fixture.backend->commit());

    fixture.terminal->control_notifications.push_back(TerminalControl::Quit);
    const auto quit = fixture.backend->poll_event();
    ASSERT_TRUE(quit.has_value());
    EXPECT_EQ(quit->payload["key"], "Ctrl+\\");
    EXPECT_EQ(fixture.backend->commits_attempted(), 1u);
    EXPECT_EQ(fixture.backend->commits_succeeded(), 1u);
}

TEST(LegacyWindowsConsoleBackend, RuntimeSessionOwnsFrameInputAndRestoration) {
    VirtualClock clock;
    Application app("legacy-runtime", clock);
    auto terminal = std::make_unique<FakeLegacyTransport>();
    FakeLegacyTransport* raw_terminal = terminal.get();
    LegacyWindowsConsoleBackend::Config config;
    config.environment = EnvHints{};
    LegacyWindowsConsoleBackend backend(
        std::move(terminal), clock, [&app] { return app.next_sequence(); },
        config);
    render::FramePipeline pipeline(backend, clock);
    LegacyRuntimeRoot root;
    pipeline.mount_ref("root", &root);
    RuntimeSession session(app, backend, pipeline);
    std::vector<Event> input;
    session.set_event_handler([&](Event& event) {
        input.push_back(event);
        (void)session.request_shutdown("typed quit");
    });

    session.start();
    ASSERT_EQ(raw_terminal->successful.size(), 1u);
    EXPECT_EQ(raw_terminal->successful.front().cells.front().glyph, u'R');
    raw_terminal->reads.push_back(ReadResult{ReadStatus::Data, "q"});
    EXPECT_EQ(session.run_cycle().backend_events, 1u);
    ASSERT_EQ(input.size(), 1u);
    EXPECT_EQ(input.front().payload["text"], "q");
    EXPECT_EQ(session.run_cycle().queue_messages, 1u);
    EXPECT_EQ(app.state(), AppState::TERMINATED);
    EXPECT_EQ(
        raw_terminal->operations,
        (std::vector<std::string>{"acquire", "restore_input", "release"}));
}

class VtUnavailableBackend : public HeadlessBackend {
public:
    const CapabilityProfile& initialize() override {
        throw WindowsVtUnavailableError("injected VT rejection");
    }
};

class OtherInitializationFailureBackend : public HeadlessBackend {
public:
    const CapabilityProfile& initialize() override {
        throw BackendError(BackendErrorKind::Fatal, "initialize",
                           "injected unrelated failure");
    }
};

// Covers AVUI-BCK-009: the tiered selector prefers VT and falls
// back to the legacy console API only on typed VT unavailability.
TEST(TieredWindowsBackend, FallsBackOnlyForTypedVtUnavailability) {
    std::size_t fallbacks = 0;
    TieredWindowsBackend preferred(
        [] { return std::make_unique<HeadlessBackend>(); },
        [&fallbacks] {
            ++fallbacks;
            return std::make_unique<HeadlessBackend>();
        });
    EXPECT_EQ(preferred.initialize().backend.name, "headless");
    EXPECT_EQ(preferred.selected_tier(), WindowsTerminalTier::Vt);
    EXPECT_EQ(fallbacks, 0u);
    preferred.shutdown();
    EXPECT_EQ(preferred.selected_tier(), WindowsTerminalTier::Unselected);
    EXPECT_EQ(preferred.initialize().backend.name, "headless");
    EXPECT_EQ(preferred.selected_tier(), WindowsTerminalTier::Vt);
    preferred.shutdown();

    TieredWindowsBackend selected(
        [] { return std::make_unique<VtUnavailableBackend>(); },
        [&fallbacks] {
            ++fallbacks;
            return std::make_unique<HeadlessBackend>();
        });
    EXPECT_EQ(selected.initialize().backend.name, "headless");
    EXPECT_EQ(selected.selected_tier(), WindowsTerminalTier::Legacy);
    EXPECT_EQ(fallbacks, 1u);
    EXPECT_EQ(selected.size(), (Size{80, 24}));
    selected.shutdown();

    TieredWindowsBackend rejected(
        [] { return std::make_unique<OtherInitializationFailureBackend>(); },
        [&fallbacks] {
            ++fallbacks;
            return std::make_unique<HeadlessBackend>();
        });
    EXPECT_THROW(rejected.initialize(), BackendError);
    EXPECT_EQ(rejected.selected_tier(), WindowsTerminalTier::Unselected);
    EXPECT_EQ(fallbacks, 1u);
}

// PORT-011: every Backend contract operation must reach exactly the selected
// tier, including the BCK-020 clipboard writer; mid-session failures
// stay on the selected tier and never re-run initialization or fallback.
// Recordings go into a test-owned sink: the tier wrapper destroys its
// backend on shutdown(), so the double must not own the evidence.
struct RecordingSink {
    std::vector<std::string> operations;
    std::vector<std::string> clipboard_texts;

    std::size_t count(const std::string& name) const {
        return static_cast<std::size_t>(std::count(
            operations.begin(), operations.end(), name));
    }
};

class RecordingBackend final : public HeadlessBackend {
public:
    explicit RecordingBackend(RecordingSink* sink) : sink_(sink) {}

    const CapabilityProfile& initialize() override {
        record("initialize");
        return HeadlessBackend::initialize();
    }
    void shutdown() override {
        record("shutdown");
        HeadlessBackend::shutdown();
    }
    Size size() const override {
        record("size");
        return HeadlessBackend::size();
    }
    std::optional<Event> poll_event() override {
        record("poll_event");
        return HeadlessBackend::poll_event();
    }
    std::size_t pending_events() const override {
        record("pending_events");
        return HeadlessBackend::pending_events();
    }
    bool wait_for_event(std::int64_t timeout_ms) override {
        record("wait_for_event");
        return HeadlessBackend::wait_for_event(timeout_ms);
    }
    bool take_shutdown_request() override {
        record("take_shutdown_request");
        return HeadlessBackend::take_shutdown_request();
    }
    void begin_transaction() override {
        record("begin_transaction");
        HeadlessBackend::begin_transaction();
    }
    void write_run(Point at, const Style& style,
                   const std::vector<Cell>& cells) override {
        record("write_run");
        HeadlessBackend::write_run(at, style, cells);
    }
    void clear_region(Rect rect, const Style& style) override {
        record("clear_region");
        HeadlessBackend::clear_region(rect, style);
    }
    void set_cursor(const Cursor& cursor) override {
        record("set_cursor");
        HeadlessBackend::set_cursor(cursor);
    }
    void hide_cursor() override {
        record("hide_cursor");
        HeadlessBackend::hide_cursor();
    }
    bool commit() override {
        record("commit");
        return HeadlessBackend::commit();
    }
    void set_title(const std::string& title) override {
        record("set_title");
        HeadlessBackend::set_title(title);
    }
    bool write_clipboard(std::string_view text) override {
        record("write_clipboard");
        sink_->clipboard_texts.emplace_back(text);
        return HeadlessBackend::write_clipboard(text);
    }
    InputModes set_input_modes(const InputModes& requested) override {
        record("set_input_modes");
        return HeadlessBackend::set_input_modes(requested);
    }
    const CapabilityProfile& capabilities() const override {
        record("capabilities");
        return HeadlessBackend::capabilities();
    }

private:
    void record(const std::string& name) const {
        sink_->operations.push_back(name);
    }
    RecordingSink* sink_;
};

const std::vector<std::string>& driven_contract_operations() {
    // The tier's initialize() fetches the freshly initialized tier's profile
    // ("capabilities") before the driven contract continues.
    static const std::vector<std::string> operations = {
        "initialize", "capabilities", "size", "poll_event", "pending_events",
        "wait_for_event", "take_shutdown_request", "begin_transaction",
        "write_run", "clear_region", "set_cursor", "hide_cursor", "commit",
        "set_title", "write_clipboard", "set_input_modes", "capabilities"};
    return operations;
}

void drive_full_contract(Backend& backend) {
    (void)backend.initialize();
    (void)backend.size();
    (void)backend.poll_event();
    (void)backend.pending_events();
    (void)backend.wait_for_event(0);
    (void)backend.take_shutdown_request();
    backend.begin_transaction();
    Cell cell;
    cell.grapheme = "A";
    backend.write_run(Point{0, 0}, Style{}, {cell});
    backend.clear_region(Rect{0, 0, 1, 1}, Style{});
    backend.set_cursor(Cursor{});
    backend.hide_cursor();
    EXPECT_TRUE(backend.commit());
    backend.set_title("tier");
    EXPECT_FALSE(backend.write_clipboard("payload"));
    (void)backend.set_input_modes(InputModes{});
    (void)backend.capabilities();
}

TEST(TieredWindowsBackend, DelegatesTheFullContractToTheVtTier) {
    RecordingSink sink;
    RecordingBackend* vt = nullptr;
    TieredWindowsBackend tiered(
        [&sink, &vt]() -> std::unique_ptr<Backend> {
            auto made = std::make_unique<RecordingBackend>(&sink);
            vt = made.get();
            return made;
        },
        [] { return std::make_unique<HeadlessBackend>(); });

    drive_full_contract(tiered);
    EXPECT_EQ(tiered.selected_tier(), WindowsTerminalTier::Vt);
    ASSERT_NE(vt, nullptr);
    EXPECT_EQ(sink.operations, driven_contract_operations());
    EXPECT_EQ(sink.clipboard_texts, (std::vector<std::string>{"payload"}));

    tiered.shutdown();
    EXPECT_EQ(sink.operations.back(), "shutdown");
}

TEST(TieredWindowsBackend, DelegatesTheFullContractToTheLegacyTier) {
    RecordingSink sink;
    TieredWindowsBackend tiered(
        [] { return std::make_unique<VtUnavailableBackend>(); },
        [&sink]() -> std::unique_ptr<Backend> {
            return std::make_unique<RecordingBackend>(&sink);
        });

    drive_full_contract(tiered);
    EXPECT_EQ(tiered.selected_tier(), WindowsTerminalTier::Legacy);
    EXPECT_EQ(sink.operations, driven_contract_operations());
    EXPECT_EQ(sink.count("initialize"), 1u);

    tiered.shutdown();
}

TEST(TieredWindowsBackend,
     RecoverableCommitFailureStaysOnTierWithoutReinitializing) {
    RecordingSink sink;
    RecordingBackend* vt = nullptr;
    TieredWindowsBackend tiered(
        [&sink, &vt]() -> std::unique_ptr<Backend> {
            auto made = std::make_unique<RecordingBackend>(&sink);
            vt = made.get();
            return made;
        },
        [] { return std::make_unique<HeadlessBackend>(); });
    (void)tiered.initialize();
    ASSERT_NE(vt, nullptr);

    tiered.begin_transaction();
    EXPECT_TRUE(tiered.commit());
    vt->fail_next_commits(1);
    tiered.begin_transaction();
    EXPECT_FALSE(tiered.commit());

    // A recoverable output error is tier-local: same tier, no second
    // initialize(), and the next commit succeeds again.
    EXPECT_EQ(tiered.selected_tier(), WindowsTerminalTier::Vt);
    EXPECT_EQ(sink.count("initialize"), 1u);
    tiered.begin_transaction();
    EXPECT_TRUE(tiered.commit());
    EXPECT_EQ(sink.count("initialize"), 1u);
}

TEST(TieredWindowsBackend, TypedMidSessionFailurePropagatesWithoutFallback) {
    std::size_t fallbacks = 0;
    RecordingSink sink;
    RecordingBackend* vt = nullptr;
    TieredWindowsBackend tiered(
        [&sink, &vt]() -> std::unique_ptr<Backend> {
            auto made = std::make_unique<RecordingBackend>(&sink);
            vt = made.get();
            return made;
        },
        [&fallbacks]() -> std::unique_ptr<Backend> {
            ++fallbacks;
            return std::make_unique<HeadlessBackend>();
        });
    (void)tiered.initialize();
    ASSERT_NE(vt, nullptr);

    vt->fail_next_commit_fatal();
    tiered.begin_transaction();
    EXPECT_THROW(tiered.commit(), BackendError);
    EXPECT_EQ(tiered.selected_tier(), WindowsTerminalTier::Vt);
    EXPECT_EQ(fallbacks, 0u);
    EXPECT_EQ(sink.count("initialize"), 1u);
}

TEST(LegacyWindowsConsoleBackend, NeverAdvertisesClipboard) {
    LegacyWindowsConsoleBackend::Config config;
    config.environment = EnvHints{};
    LegacyFixture fixture(config);
    const CapabilityProfile& profile = fixture.backend->initialize();
    EXPECT_EQ(profile.output.clipboard, ClipboardMode::None);
    EXPECT_FALSE(fixture.backend->write_clipboard("legacy"));
}

} // namespace
} // namespace avui::backend::ansi_vt
