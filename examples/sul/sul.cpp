// Native twin of sul.py. The only shared input is the indexed pixel art and
// captions.
#include <array>
#include <avui/backend/ansi_vt.hpp>
#include <avui/backend/headless.hpp>
#include <avui/text/grapheme.hpp>
#include <chrono>
#include <fstream>
#include <iostream>
#include <nlohmann/json.hpp>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace {
using Json = nlohmann::json;
using Backend = avui::backend::Backend;
using Row = std::array<avui::Cell, 108>;
struct Player {
  int scene = 0, choice = 0, tick = 0;
  bool paused = false;

  bool handle(const std::string &key) {
    if (key == "q" || key == "Escape" || key == "Ctrl+C")
      return false;
    if (key == "1" || key == "2" || key == "3") {
      scene = key[0] - '1';
      choice = tick = 0;
    } else if (key == "a" || key == "d" || key == "Left" || key == "Right") {
      choice = (choice + ((key == "d" || key == "Right") ? 1 : 2)) % 3;
      tick = 0;
    } else if (key == " " || key == "Space") {
      paused = !paused;
    }
    return true;
  }

  void animate(std::vector<std::string> &art) const {
    if (scene == 0) {
      for (int i = 0; i < 3; ++i) {
        int x = std::array{40, 48, 91}[i] + tick % 4;
        int y = 28 + (tick + i * 4) % 8;
        art[y][x] = 'n';
        for (int dx : {-1, 1})
          art[y - tick % 2][x + dx] = "phw"[i];
      }
    } else if (scene == 1) {
      for (int i = 0; i < 23; ++i) {
        int height = (i * i + tick * (i % 3 + 1) + choice * 4) % 9;
        for (int h = 0; h <= height; ++h)
          art[59 - h][57 + i * 2] = "mmmttyepp"[h];
      }
    } else {
      for (auto [x, y] :
           std::array{avui::Point{42, 14}, avui::Point{93, 4},
                      avui::Point{53, 46}, avui::Point{100, 48}}) {
        for (int d = -(tick % 4); d <= tick % 4; ++d)
          art[y][x + d] = art[y + d][x] = "wyet"[tick % 4];
      }
    }
  }
};

struct Book {
  Json pages;
  std::array<avui::Color, 128> palette{};
  Book() {
    std::ifstream file(SUL_BOOK);
    Json book = Json::parse(file);
    pages = book.at("scenes");
    for (auto &[key, value] : book.at("palette").items()) {
      const auto rgb = std::stoul(value.get<std::string>(), nullptr, 16);
      palette.at(key.at(0)) =
          avui::Color::rgb(rgb >> 16, (rgb >> 8) & 255, rgb & 255);
    }
  }
  avui::Style style(char fg, char bg) const {
    avui::Style s;
    s.fg = palette.at(fg);
    s.bg = palette.at(bg);
    return s;
  }

  void compose(std::vector<Row> &rows, const Player &state) const {
    int scene = state.scene;
    const auto &page = pages.at(scene);
    auto art = page.at("art").get<std::vector<std::string>>();
    if (art.size() != 72)
      throw std::runtime_error("Expected 72 rows");
    for (const auto &row : art)
      if (row.size() != 108)
        throw std::runtime_error("Expected 108 columns");
    state.animate(art);
    for (int y = 0; y < 36; ++y) {
      for (int x = 0; x < 108; ++x) {
        rows[y][x].grapheme = "▀";
        rows[y][x].style = style(art[y * 2][x], art[y * 2 + 1][x]);
      }
    }
    // The fixture uses single-column clusters throughout, including accents.
    auto label = [&](int x, int y, std::string text, char fg, char bg,
                     int width = 0) {
      for (int n = int(avui::text::grapheme_count(text)); n < width; ++n)
        text += ' ';
      for (const auto g : avui::text::graphemes(text)) {
        auto &cell = rows.at(y).at(x++);
        cell.grapheme = g;
        cell.style = style(fg, bg);
      }
    };
    int x = scene == 1 ? 57 : 4, y = scene == 1 ? 15 : 16;
    char accent = "ymt"[scene];
    label(x, y - 2,
          std::array{"  CAMPO  /  O QUE VAMOS FAZER?", "  FITA 01  /  LADO A",
                     "  DESTINO  /  GATO EM ÓRBITA"}[scene],
          accent, 'n', 34);
    for (int i = 0; i < 3; ++i) {
      const bool hit = i == state.choice;
      auto name = page.at("options").at(i).get<std::string>();
      label(x, y + 2 * i,
            std::string(hit ? "  ▶  0" : "     0") + std::to_string(i + 1) +
                "   " + name,
            hit ? 'n' : 'w', hit ? accent : 'n', 34);
    }
    label(x, y + 6,
          "  " + page.at("labels").at(state.choice).get<std::string>(), 'w',
          'b', 34);
    if (scene == 0)
      label(4, 2, " AVUI  /  UM DIA NO ", 'w', 'k');
    if (scene == 1) {
      label(57, 2, " AVUI  /  RÁDIO SUL ", 'n', 'p');
      label(3, 29, " 33 RPM ", 'n', 'y');
    }
    if (scene == 2)
      label(4, 2, " AVUI  /  EXPEDIÇÃO 08 ", 'n', 'm');
    const char bg = "kbn"[scene];
    label(3, 33, " 1 PAMPA   2 BAILE   3 COSMOS ", 'n', accent);
    label(37, 33, "A/D  escolher     ESPAÇO  pausa     Q  sair", 'w', bg);
    label(91, 33, state.paused ? "PAUSA" : "ATIVO", accent, bg);
    for (int i = 0; i < 6 + state.tick * 6; ++i)
      label(3 + i, 35, "━", accent, bg);
  }
};

void draw(Backend &screen, const Book &book, const Player &state, bool live,
          std::vector<Row> &previous) {
  std::vector<Row> rows(36);
  book.compose(rows, state);
  bool small = screen.size().width < 108 || screen.size().height < 36;
  if (!live || small) {
    screen.begin_transaction();
    screen.hide_cursor();
  }
  if (small) {
    previous.clear();
    std::vector<avui::Cell> cells;
    for (char ch : std::string("108 x 36")) {
      if (int(cells.size()) >= screen.size().width)
        break;
      cells.emplace_back();
      cells.back().grapheme = ch;
    }
    screen.write_run({0, 0}, book.style('w', 'n'), cells);
  } else {
    for (int y = 0; y < 36; ++y) {
      const auto &row = rows[y];
      if (!previous.empty() && row == previous[y])
        continue;
      for (int attempt = 0;; ++attempt) {
        if (live) {
          screen.begin_transaction();
          screen.hide_cursor();
        }
        for (int x = 0; x < 108;) {
          int end = x + 1;
          while (end < 108 && row[x].style == row[end].style)
            ++end;
          screen.write_run({x, y}, row[x].style,
                           {row.begin() + x, row.begin() + end});
          x = end;
        }
        if (!live || screen.commit())
          break;
        if (attempt >= 2)
          throw std::runtime_error("Terminal did not drain");
        std::this_thread::sleep_for(std::chrono::milliseconds(8));
      }
    }
    if (live)
      previous = std::move(rows);
  }
  if ((!live || small) && !screen.commit())
    throw std::runtime_error("Frame commit failed");
}
} // namespace

int main(int argc, char **argv) try {
  Book book;
  Player state;
  bool live = false;
  if (argc < 2)
    throw std::runtime_error(
        "sul pampa|baile|cosmos [--live] [--tick N] [--choice N]");
  while (state.scene < 3 && book.pages.at(state.scene).at("name") != argv[1])
    ++state.scene;
  if (state.scene == 3)
    throw std::runtime_error("Unknown scene");
  for (int i = 2; i < argc; ++i) {
    std::string flag = argv[i];
    if (flag == "--live")
      live = true;
    else if (flag == "--tick" && i + 1 < argc)
      state.tick = std::stoi(argv[++i]);
    else if (flag == "--choice" && i + 1 < argc)
      state.choice = std::stoi(argv[++i]);
    else
      throw std::runtime_error("Unknown or incomplete argument");
  }
  if (state.tick < 0 || state.tick > 15 || state.choice < 0 || state.choice > 2)
    throw std::runtime_error("Use tick 0..15 and choice 0..2");
  std::unique_ptr<Backend> screen;
  if (live)
    screen = avui::backend::ansi_vt::make_native_terminal_backend();
  else
    screen = std::make_unique<avui::backend::HeadlessBackend>(
        avui::backend::HeadlessBackend::Config{{108, 36}, "sul", 1});
  (void)screen->initialize();
  struct Restore {
    Backend &backend;
    ~Restore() { backend.shutdown(); }
  } restore{*screen};
  std::vector<Row> previous;
  for (;;) {
    draw(*screen, book, state, live, previous);
    if (!live) {
      std::cout
          << static_cast<avui::backend::HeadlessBackend &>(*screen).plain_text()
          << '\n';
      break;
    }
    if (screen->take_shutdown_request())
      break;
    if (screen->wait_for_event(150)) {
      auto e = screen->poll_event();
      if (e && e->type == "terminal.resize")
        previous.clear();
      if (e && (e->type == "input.text" || e->type == "input.key.pressed") &&
          !state.handle(
              e->payload.value(e->type == "input.text" ? "text" : "key", "")))
        break;
    } else if (!state.paused)
      state.tick = (state.tick + 1) % 16;
  }
  return 0;
} catch (const std::exception &e) {
  std::cerr << e.what() << '\n';
  return 1;
}
