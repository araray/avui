// Input normalization tests (§5.6.5, AVUI-EVT-004/AVUI-EVT-005) + key naming.
#include <gtest/gtest.h>

#include <string>
#include <vector>

#include <avui/input/normalizer.hpp>
#include <avui/runtime/scheduler.hpp>

namespace avui::input::test {
namespace {

// --- key naming table (§5.6.5 stable names) ---

TEST(KeyNaming, CanonicalChords) {
    EXPECT_EQ(make_chord("Enter").canonical(), "Enter");
    EXPECT_EQ(make_chord("Tab", {"shift"}).canonical(), "Shift+Tab");
    EXPECT_EQ(make_chord("c", {"ctrl"}).canonical(), "Ctrl+C");
    EXPECT_EQ(make_chord("F24").canonical(), "F24");
    EXPECT_EQ(make_chord("Left", {"shift", "ctrl"}).canonical(),
              "Ctrl+Shift+Left");
    EXPECT_EQ(make_chord("\\", {"ctrl"}).canonical(), "Ctrl+\\");
}

TEST(KeyNaming, ParseRoundTrip) {
    for (const char* spelling :
         {"Enter", "Shift+Tab", "Ctrl+C", "F1", "F24", "Ctrl+Alt+Delete", "Up",
          "PageDown", "Space", "Ctrl+\\", "Alt+-", "Ctrl++"}) {
        EXPECT_EQ(parse_key_chord(spelling).canonical(), spelling) << spelling;
    }
}

TEST(KeyNaming, RejectsUnknown) {
    EXPECT_THROW(parse_key_chord(""), KeyError);
    EXPECT_THROW(make_chord("F25"), KeyError);
    EXPECT_THROW(make_chord("Banana"), KeyError);
    EXPECT_THROW(make_chord("A", {"hyper"}), KeyError);
    // A bare "+" chord spells the '+' key itself.
    EXPECT_EQ(parse_key_chord("+").canonical(), "+");
    EXPECT_EQ(parse_key_chord("Ctrl+").canonical(), "Ctrl++");
}

struct NormFixture : ::testing::Test {
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter{[this] { return ++seq; }, clock, "backend:test"};
    NormalizerConfig config;
    InputNormalizer norm{clock, emitter, config};

    std::vector<Event> feed(std::string_view bytes) {
        return norm.feed(bytes).events;
    }
    std::vector<std::string> types(const std::vector<Event>& evs) {
        std::vector<std::string> out;
        for (const Event& e : evs) {
            out.push_back(e.type);
        }
        return out;
    }
};

TEST(InputNormalizerConfig, RejectsNegativeDelayAndZeroSequenceBound) {
    VirtualClock clock;
    std::uint64_t seq = 0;
    EventEmitter emitter{[&seq] { return ++seq; }, clock, "backend:test"};
    NormalizerConfig invalid;
    invalid.esc_delay_ms = -1;
    EXPECT_THROW(InputNormalizer(clock, emitter, invalid),
                 std::invalid_argument);
    invalid.esc_delay_ms = 0;
    invalid.max_sequence_bytes = 0;
    EXPECT_THROW(InputNormalizer(clock, emitter, invalid),
                 std::invalid_argument);
}

TEST_F(NormFixture, PrintableTextEvents) {
    const auto evs = feed("hi");
    ASSERT_EQ(evs.size(), 2u);
    EXPECT_EQ(types(evs),
              (std::vector<std::string>{"input.text", "input.text"}));
    EXPECT_EQ(evs[0].payload["text"], "h");
    EXPECT_EQ(evs[1].payload["text"], "i");
}

TEST_F(NormFixture, ResetDropsPartialDecoderStateAcrossTerminalReacquisition) {
    EXPECT_TRUE(feed("\x1b").empty());
    EXPECT_TRUE(norm.esc_deadline_ms().has_value());
    norm.reset();
    EXPECT_FALSE(norm.esc_deadline_ms().has_value());
    clock.advance_ms(config.esc_delay_ms);
    EXPECT_TRUE(norm.poll_timeouts().events.empty());
    const auto events = feed("x");
    ASSERT_EQ(events.size(), 1u);
    EXPECT_EQ(events.front().type, "input.text");
    EXPECT_EQ(events.front().payload["text"], "x");
}

TEST_F(NormFixture, Utf8MultibyteSplitAcrossReads) {
    // U+1F600 = F0 9F 98 80, split mid-sequence (§5.3.1 grapheme-safe).
    auto evs = feed("\xF0\x9F");
    EXPECT_TRUE(evs.empty()); // held, nothing partial emitted
    evs = feed("\x98\x80");
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].type, "input.text");
    EXPECT_EQ(evs[0].payload["text"], "\xF0\x9F\x98\x80");
}

TEST_F(NormFixture, GraphemeClustersStayWhole) {
    // "👨‍👩‍👧" (ZWJ family) is ONE grapheme cluster → one text
    // event.
    const auto evs = feed("\xF0\x9F\x91\xA8\xE2\x80\x8D\xF0\x9F\x91\xA9\xE2"
                          "\x80\x8D\xF0\x9F\x91\xA7");
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].payload["text"].get<std::string>().size(), 18u);
}

TEST_F(NormFixture, NamedControlKeys) {
    struct Case {
        const char* bytes;
        const char* key;
    };
    for (const auto& c : std::vector<Case>{{"\r", "Enter"},
                                           {"\n", "Enter"},
                                           {"\t", "Tab"},
                                           {"\x7F", "Backspace"},
                                           {"\x01", "Ctrl+A"},
                                           {"\x03", "Ctrl+C"},
                                           {"\x1A", "Ctrl+Z"},
                                           {"\x1C", "Ctrl+\\"}}) {
        auto evs = feed(c.bytes);
        ASSERT_EQ(evs.size(), 1u) << c.key;
        EXPECT_EQ(evs[0].type, "input.key.pressed");
        EXPECT_EQ(evs[0].payload["key"], c.key);
        EXPECT_EQ(evs[0].payload["repeat"], false);
    }
    // NUL byte (Ctrl+Space) — needs an explicit-length view; "\x00" is empty.
    {
        const auto evs = feed(std::string_view("\0", 1));
        ASSERT_EQ(evs.size(), 1u);
        EXPECT_EQ(evs[0].payload["key"], "Ctrl+Space");
    }
    // Ctrl+C carries its modifier set (Schema 5.3).
    const auto evs = feed("\x03");
    EXPECT_EQ(evs[0].modifiers, (std::vector<std::string>{"ctrl"}));
}

TEST_F(NormFixture, CsiFunctionKeysAndModifiers) {
    struct Case {
        const char* bytes;
        const char* key;
    };
    for (const auto& c :
         std::vector<Case>{{"\x1b[A", "Up"},
                           {"\x1b[B", "Down"},
                           {"\x1b[C", "Right"},
                           {"\x1b[D", "Left"},
                           {"\x1b[H", "Home"},
                           {"\x1b[F", "End"},
                           {"\x1b[Z", "Shift+Tab"},
                           {"\x1b[2~", "Insert"},
                           {"\x1b[3~", "Delete"},
                           {"\x1b[5~", "PageUp"},
                           {"\x1b[6~", "PageDown"},
                           {"\x1b[15~", "F5"},
                           {"\x1b[24~", "F12"},
                           {"\x1b[1;5A", "Ctrl+Up"},
                           {"\x1b[1;2D", "Shift+Left"},
                           {"\x1b[3;4~", "Alt+Shift+Delete"},
                           {"\x1b[1;8H", "Ctrl+Alt+Shift+Home"}}) {
        auto evs = feed(c.bytes);
        ASSERT_EQ(evs.size(), 1u) << c.key;
        EXPECT_EQ(evs[0].payload["key"], c.key) << c.bytes;
    }
}

TEST_F(NormFixture, KittyKeyboardTextNamedKeysModifiersAndRepeat) {
    auto evs = feed("\x1b[97u"); // printable "a"
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].type, "input.text");
    EXPECT_EQ(evs[0].payload["text"], "a");

    evs = feed("\x1b[97;5u"); // Ctrl+A
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].payload["key"], "Ctrl+A");
    EXPECT_EQ(evs[0].modifiers, (std::vector<std::string>{"ctrl"}));

    evs = feed("\x1b[57352;1:2u"); // repeating Up
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].payload["key"], "Up");
    EXPECT_EQ(evs[0].payload["repeat"], true);

    evs = feed("\x1b[57368;3u"); // Alt+F5
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].payload["key"], "Alt+F5");
}

TEST_F(NormFixture, KittyKeyboardAssociatedTextIsGraphemeSafe) {
    // Associated text e + U+0301 is emitted as one composed grapheme event.
    const auto evs = feed("\x1b[101;1;101:769u");
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].type, "input.text");
    EXPECT_EQ(evs[0].payload["text"], "e\xCC\x81");
}

TEST_F(NormFixture, KittyAssociatedTextFlagGatesTheTextParameter) {
    // AVUI-BCK-016: the associated-text parameter only decodes while the
    // flag-16 push is in force; with the flag off the same bytes decode as
    // an ordinary kitty key report and the text parameter is ignored.
    NormalizerConfig gated_config;
    gated_config.kitty_associated_text = false;
    InputNormalizer gated{clock, emitter, gated_config};

    auto gated_events = gated.feed("\x1b[97;5;97u").events;
    ASSERT_EQ(gated_events.size(), 1u);
    EXPECT_EQ(gated_events[0].type, "input.key.pressed");
    EXPECT_EQ(gated_events[0].payload["key"], "Ctrl+A");

    gated_events = gated.feed("\x1b[101;1;101:769u").events;
    ASSERT_EQ(gated_events.size(), 1u);
    EXPECT_EQ(gated_events[0].type, "input.text");
    EXPECT_EQ(gated_events[0].payload["text"], "e");

    // Default (flag on): associated text wins over the modified report.
    const auto events = feed("\x1b[97;5;97u");
    ASSERT_EQ(events.size(), 1u);
    EXPECT_EQ(events[0].type, "input.text");
    EXPECT_EQ(events[0].payload["text"], "a");
}

TEST_F(NormFixture, KittyKeyboardReleaseAndMalformedSequencesAreDropped) {
    EXPECT_TRUE(feed("\x1b[97;1:3u").empty());
    EXPECT_TRUE(feed("\x1b[999999999999999999999u").empty());
    EXPECT_TRUE(feed("\x1b[55296u").empty()); // surrogate, not scalar
}

TEST_F(NormFixture, LateXtversionReplyIsDroppedButAltPStillResolves) {
    EXPECT_TRUE(feed("\x1bP>|kitty(0.42)\x1b\\").empty());

    EXPECT_TRUE(feed("\x1bP").empty());
    clock.advance_ms(config.esc_delay_ms);
    const auto evs = norm.poll_timeouts().events;
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].payload["key"], "Alt+P");
}

TEST_F(NormFixture, Ss3FunctionKeys) {
    for (const auto& c :
         std::vector<std::pair<const char*, const char*>>{{"\x1bOP", "F1"},
                                                          {"\x1bOQ", "F2"},
                                                          {"\x1bOR", "F3"},
                                                          {"\x1bOS", "F4"},
                                                          {"\x1bOH", "Home"}}) {
        auto evs = feed(c.first);
        ASSERT_EQ(evs.size(), 1u);
        EXPECT_EQ(evs[0].payload["key"], c.second);
    }
}

// Escape disambiguation (DS:EVT-031): under the VirtualClock.
TEST_F(NormFixture, LoneEscResolvesAfterEscDelay) {
    EXPECT_TRUE(feed("\x1b").empty()); // within the 25 ms window: held
    clock.advance_ms(24);
    EXPECT_TRUE(norm.poll_timeouts().events.empty());
    clock.advance_ms(1); // t = 25 ms
    const auto evs = norm.poll_timeouts().events;
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].payload["key"], "Esc");
}

TEST_F(NormFixture, AltChordVsEscThenKey) {
    // Alt+X: ESC followed by 'x' inside the window.
    auto evs = feed("\x1bx");
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].payload["key"], "Alt+X");
    EXPECT_EQ(evs[0].modifiers, (std::vector<std::string>{"alt"}));

    // ESC, window elapses, then 'x': Esc key, then text.
    EXPECT_TRUE(feed("\x1b").empty());
    clock.advance_ms(30);
    evs = norm.poll_timeouts().events;
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].payload["key"], "Esc");
    evs = feed("x");
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].type, "input.text");
    EXPECT_EQ(evs[0].payload["text"], "x");
}

TEST_F(NormFixture, AltShiftLetter) {
    const auto evs = feed("\x1b"
                          "X");
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].payload["key"], "Alt+Shift+X");
}

TEST_F(NormFixture, BracketedPaste) {
    auto evs = feed("\x1b[200~hello ");
    EXPECT_TRUE(evs.empty()); // until the terminator
    evs = feed("world\x1b[201~");
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].type, "input.paste");
    EXPECT_EQ(evs[0].payload["text"], "hello world");
    EXPECT_EQ(evs[0].payload["size"], 11);
    EXPECT_EQ(evs[0].payload["truncated"], false);
}

TEST_F(NormFixture, BracketedPasteCapTruncates) {
    // A tiny cap for the test (production default is 1 MiB, §5.6.5).
    NormalizerConfig tiny;
    tiny.paste_cap_bytes = 4;
    InputNormalizer small(clock, emitter, tiny);
    auto all = small.feed("\x1b[200~abcdefgh\x1b[201~").events;
    // The paste event: payload capped at 4 bytes, truncated flagged.
    ASSERT_EQ(all.size(), 1u);
    EXPECT_EQ(all[0].type, "input.paste");
    EXPECT_EQ(all[0].payload["text"], "abcd");
    EXPECT_EQ(all[0].payload["size"], 8); // received before capping
    EXPECT_EQ(all[0].payload["truncated"], true);
}

TEST_F(NormFixture, SgrMouse) {
    // SGR 1006: press left at (1-based) col 5 row 3.
    auto evs = feed("\x1b[<0;5;3M");
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].type, "input.mouse.pressed");
    EXPECT_EQ(evs[0].payload["button"], "left");
    EXPECT_EQ(evs[0].payload["x"], 4);
    EXPECT_EQ(evs[0].payload["y"], 2);

    evs = feed("\x1b[<0;5;3m"); // release
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].type, "input.mouse.released");

    evs = feed("\x1b[<64;1;1M"); // wheel up
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].type, "input.mouse.wheel");
    EXPECT_EQ(evs[0].payload["delta_y"], 1);

    evs = feed("\x1b[<16;2;2M"); // ctrl+left press
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].modifiers, (std::vector<std::string>{"ctrl"}));
}

TEST_F(NormFixture, MouseMotionCoalesces) {
    const auto evs = feed("\x1b[<35;1;1M\x1b[<35;2;1M\x1b[<35;3;1M");
    ASSERT_EQ(evs.size(), 1u); // coalesced to the latest position
    EXPECT_EQ(evs[0].type, "input.mouse.moved");
    EXPECT_EQ(evs[0].payload["x"], 2);
}

TEST_F(NormFixture, X10MouseFallback) {
    // ESC [ M cb cx cy, bytes offset by 32: button 0 (left), col 10, row 4.
    std::string bytes = "\x1b[M";
    bytes += static_cast<char>(32 + 0);
    bytes += static_cast<char>(32 + 10);
    bytes += static_cast<char>(32 + 4);
    const auto evs = feed(bytes);
    ASSERT_EQ(evs.size(), 1u);
    EXPECT_EQ(evs[0].type, "input.mouse.pressed");
    EXPECT_EQ(evs[0].payload["button"], "left");
    EXPECT_EQ(evs[0].payload["x"], 9);
    EXPECT_EQ(evs[0].payload["y"], 3);
}

TEST_F(NormFixture, EofRequestsShutdownAndFlushes) {
    EXPECT_TRUE(feed("\x1b").empty()); // held ESC
    const NormalizeResult r = norm.end_of_input();
    EXPECT_TRUE(r.shutdown_requested); // §5.6.5 → file 03 §4.3.3
    ASSERT_EQ(r.events.size(), 1u);    // the held ESC resolves to Esc
    EXPECT_EQ(r.events[0].payload["key"], "Esc");
}

TEST_F(NormFixture, HeldSequenceTimesOutToEscPlusText) {
    // Incomplete CSI held past the window: Esc, then the rest as text.
    EXPECT_TRUE(feed("\x1b[1").empty());
    clock.advance_ms(30);
    const auto evs = norm.poll_timeouts().events;
    ASSERT_EQ(evs.size(), 3u);
    EXPECT_EQ(evs[0].payload["key"], "Esc");
    EXPECT_EQ(evs[1].payload["text"], "[");
    EXPECT_EQ(evs[2].payload["text"], "1");
}

TEST_F(NormFixture, PixelMouseConfigurationValidatesClampsAndResets) {
    // BCK-019: pixel geometry validates, clamps to the reported size, rides
    // motion coalescing, and clears with reset().
    EXPECT_THROW(norm.configure_pixel_mouse(0, 600, 80, 24),
                 std::invalid_argument);
    EXPECT_THROW(norm.configure_pixel_mouse(800, 600, 80, 0),
                 std::invalid_argument);

    norm.configure_pixel_mouse(800, 600, 80, 24);
    auto events = feed("\x1b[<0;400;300M");
    ASSERT_EQ(events.size(), 1u);
    EXPECT_EQ(events[0].type, "input.mouse.pressed");
    EXPECT_EQ(events[0].payload["x"], 39);
    EXPECT_EQ(events[0].payload["y"], 11);
    EXPECT_EQ(events[0].payload["pixel"]["x"], 399);
    EXPECT_EQ(events[0].payload["pixel"]["y"], 299);

    // Off-size reports clamp to the reported geometry (BCK-019).
    events = feed("\x1b[<0;9999;9999M");
    ASSERT_EQ(events.size(), 1u);
    EXPECT_EQ(events[0].payload["x"], 79);
    EXPECT_EQ(events[0].payload["y"], 23);
    EXPECT_EQ(events[0].payload["pixel"]["x"], 799);
    EXPECT_EQ(events[0].payload["pixel"]["y"], 599);

    // Motion coalescing keeps the pixel payload of the surviving event.
    events = feed("\x1b[<35;10;10M\x1b[<35;900;900M");
    ASSERT_EQ(events.size(), 1u);
    EXPECT_EQ(events[0].payload["x"], 79);
    EXPECT_EQ(events[0].payload["pixel"]["x"], 799);
    EXPECT_EQ(events[0].payload["pixel"]["y"], 599);

    norm.clear_pixel_mouse();
    events = feed("\x1b[<0;400;300M");
    ASSERT_EQ(events.size(), 1u);
    EXPECT_EQ(events[0].payload["x"], 399);
    EXPECT_EQ(events[0].payload["y"], 299);
    EXPECT_FALSE(events[0].payload.contains("pixel"));

    // reset() drops pixel bounds with the rest of the decoder state.
    norm.configure_pixel_mouse(800, 600, 80, 24);
    norm.reset();
    events = feed("\x1b[<0;400;300M");
    ASSERT_EQ(events.size(), 1u);
    EXPECT_FALSE(events[0].payload.contains("pixel"));
}

} // namespace
} // namespace avui::input::test
