// color_roundtrip — the C++ half of the ANSI color end-to-end proof pair
// (Arcade Wing I). Python's examples/python/color_roundtrip.py renders
// three deterministic scenes through the ANSI/VT backend and checks in
// two fixtures: the exact bytes the session emitted
// (examples/fixtures/color-roundtrip.vt) and the visible-cell text those
// bytes project to (examples/fixtures/color-roundtrip-cells.txt).
//
// This tool runs the same roundtrip over the SAME bytes: it loads the
// .vt fixture, feeds it through avui::testing::VtScreen, and requires
// the projected screen to equal the cells fixture (which carries one
// trailing newline beyond the projection). On success it prints the
// fixture bytes verbatim, so a bare run prints exactly what the Python
// tool prints; on mismatch it prints a line-level diff to stderr and
// exits nonzero.
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>
#include <string_view>

#include <avui/core/geometry.hpp>
#include <avui/testing/vt_screen.hpp>

namespace {

constexpr int kWidth = 80;
constexpr int kHeight = 24;

bool read_file(const std::string& path, std::string* out) {
    std::ifstream stream(path, std::ios::binary);
    if (!stream) {
        std::cerr << "color_roundtrip: cannot open " << path << '\n';
        return false;
    }
    out->assign(std::istreambuf_iterator<char>(stream),
              std::istreambuf_iterator<char>());
    return true;
}

// One '\n'-terminated (or final, unterminated) line starting at `from`;
// advances *next past the newline. Safe at from == text.size().
std::string_view next_line(const std::string& text,
                          std::size_t from,
                          std::size_t* next) {
    const std::size_t stop = text.find('\n', from);
    if (stop == std::string::npos) {
        *next = text.size();
        return std::string_view(text).substr(from, text.size() - from);
    }
    *next = stop + 1;
    return std::string_view(text).substr(from, stop - from);
}

void report_mismatch(const std::string& screen, const std::string& fixture) {
    std::cerr << "color_roundtrip: projected cells do not match the fixture\n"
              << "  screen: " << screen.size() << " bytes, fixture: "
              << fixture.size() << " bytes\n";
    std::size_t screen_at = 0;
    std::size_t fixture_at = 0;
    std::size_t number = 1;
    while (screen_at < screen.size() || fixture_at < fixture.size()) {
        const std::string_view screen_line =
            next_line(screen, screen_at, &screen_at);
        const std::string_view fixture_line =
            next_line(fixture, fixture_at, &fixture_at);
        if (screen_line != fixture_line) {
            std::cerr << "  first difference at line " << number << ":\n"
                      << "    screen:  '" << screen_line << "'\n"
                      << "    fixture: '" << fixture_line << "'\n";
            return;
        }
        ++number;
    }
}

}  // namespace

int main() {
    std::string vt_bytes;
    std::string cells_bytes;
    if (!read_file(AVUI_EXAMPLES_FIXTURES_DIR "/color-roundtrip.vt", &vt_bytes) ||
        !read_file(AVUI_EXAMPLES_FIXTURES_DIR "/color-roundtrip-cells.txt",
                   &cells_bytes)) {
        return 1;
    }

    avui::testing::VtScreen screen(avui::Size{kWidth, kHeight});
    screen.feed(vt_bytes);
    const std::string projected = screen.plain_text();
    if (cells_bytes != projected + '\n') {
        report_mismatch(projected, cells_bytes);
        return 1;
    }

    std::cout.write(cells_bytes.data(),
                    static_cast<std::streamsize>(cells_bytes.size()));
    std::cout.flush();
    return 0;
}
