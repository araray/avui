// Render and inspect one AVUI frame without owning a terminal.
#include <iostream>
#include <string>
#include <vector>

#include <avui/backend/headless.hpp>

namespace {

std::vector<avui::Cell> cells(const std::string& text) {
    std::vector<avui::Cell> result;
    result.reserve(text.size());
    for (const char character : text) {
        avui::Cell cell;
        cell.grapheme.assign(1, character);
        result.push_back(std::move(cell));
    }
    return result;
}

} // namespace

int main() {
    avui::backend::HeadlessBackend backend(
        avui::backend::HeadlessBackend::Config{{48, 5}, "example", 4});
    (void)backend.initialize();

    avui::Style title;
    title.fg = avui::Color::rgb(90, 180, 255);
    title.attrs = title.attrs.with(avui::Attr::Bold);
    avui::Style ok;
    ok.fg = avui::Color::named(2);

    backend.begin_transaction();
    backend.write_run({2, 1}, title, cells("AVUI C++ headless example"));
    backend.write_run({2, 2}, ok, cells("deterministic transaction committed"));
    backend.write_run({2, 3}, {}, cells("No terminal modes were acquired."));
    backend.set_title("AVUI C++ API example");
    if (!backend.commit()) {
        std::cerr << "unexpected recoverable commit failure\n";
        return 1;
    }

    std::cout << backend.plain_text() << "\n\ncommits="
              << backend.commits_succeeded()
              << " runs=" << backend.styled_runs().size() << '\n';
    backend.shutdown();
    return 0;
}
