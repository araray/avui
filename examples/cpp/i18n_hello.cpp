// i18n_hello — the C++ twin of examples/python/i18n_hello.py: a
// localization greeting wall walked one section at a time through the public
// i18n surface (AVUI-I18N-001..004), compared byte-for-byte against the
// golden fixture the Python twin captured. On success the fixture bytes are
// printed to stdout; on mismatch a diff summary goes to stderr and the
// exit code is nonzero.
//
// One catalog ships as data (the builtin English catalog embedded at build
// time and reached through avui::messages::english_chain), so the
// pt-BR and ja cards run on demo catalogs built in-memory through the
// public avui.catalog/v1 constructor — the same seam hosts use to ship
// their own translations — with the English catalog last in their chains so
// the en-only farewell message resolves through CatalogChain fallback.
#include <cmath>
#include <cstddef>
#include <cstdint>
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

#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/core/state.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/i18n/catalog.hpp>
#include <avui/i18n/format.hpp>
#include <avui/i18n/formatting.hpp>
#include <avui/i18n/locale.hpp>
#include <avui/layout/containers.hpp>
#include <avui/layout/engine.hpp>
#include <avui/messages.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/text_view.hpp>

namespace {

using avui::EventEmitter;
using avui::VirtualClock;
using avui::Visibility;
using avui::Widget;
using avui::WidgetConfig;
using avui::WidgetTree;
using avui::events::Router;
using avui::i18n::Argument;
using avui::i18n::AsciiLocalization;
using avui::i18n::Catalog;
using avui::i18n::CatalogChain;
using avui::i18n::Formatter;
using avui::i18n::Locale;
using avui::i18n::MessageArguments;
using avui::layout::Axis;
using avui::layout::DockEdge;
using avui::layout::GridPlacement;
using avui::layout::LayoutEngine;
using avui::layout::Length;
using avui::widgets::Dock;
using avui::widgets::Frame;
using avui::widgets::Grid;
using avui::widgets::Label;
using avui::widgets::LabelAlign;
using avui::widgets::Stack;
using avui::widgets::StatusBar;
using avui::widgets::TextView;

const std::string kHeader =
    "AVUI i18n hello — one wall, three locales, one catalog grammar";
const std::string kAddressPrefix =
    "avui://app/avui-i18n-hello/view/main/widget/";

// Byte-identical to the Python twin's catalog literals: both runtimes parse
// the same message data. Only `en` carries the farewell message, so the
// pt-BR and ja chains must resolve it through their English fallback.
const std::string_view kEnCatalogJson = R"avui({
  "schema": "avui.catalog/v1",
  "catalog_id": "avui.example.hello",
  "language": "en",
  "version": "1.0.0",
  "fallback": [],
  "messages": {
    "example.hello.greeting": {"text": "Hello, AVUI."},
    "example.hello.unread": {
      "plural": {
        "one": "You have {count:number} unread message.",
        "other": "You have {count:number} unread messages."
      }
    },
    "example.hello.sync": {"text": "Sync finished in {elapsed:duration}."},
    "example.hello.farewell": {"text": "Goodbye from AVUI."}
  }
})avui";

const std::string_view kPtCatalogJson = R"avui({
  "schema": "avui.catalog/v1",
  "catalog_id": "avui.example.hello",
  "language": "pt-BR",
  "version": "1.0.0",
  "fallback": ["en"],
  "messages": {
    "example.hello.greeting": {"text": "Olá, AVUI."},
    "example.hello.unread": {
      "plural": {
        "one": "Você tem {count:number} mensagem não lida.",
        "other": "Você tem {count:number} mensagens não lidas."
      }
    },
    "example.hello.sync": {"text": "Sincronização concluída em {elapsed:duration}."}
  }
})avui";

const std::string_view kJaCatalogJson = R"avui({
  "schema": "avui.catalog/v1",
  "catalog_id": "avui.example.hello",
  "language": "ja",
  "version": "1.0.0",
  "fallback": ["en"],
  "messages": {
    "example.hello.greeting": {"text": "こんにちは、AVUI。"},
    "example.hello.unread": {
      "plural": {
        "other": "未読メッセージが{count:number}件あります。"
      }
    },
    "example.hello.sync": {"text": "同期が{elapsed:duration}で完了しました。"}
  }
})avui";

struct Section {
  std::string header;
  std::string title;
};

const std::vector<Section> kSections = {
    {"greetings", "Greetings — one card per locale"},
    {"plural", "Plural — format_plural(count) per locale"},
    {"duration", "Duration — {elapsed:duration} per locale"},
    {"ascii fallback", "ASCII fallback — raw utf-8 and ascii_fold(text)"},
};

const std::vector<int> kPluralCounts = {1, 4};
const std::vector<double> kDurations = {330.0, 3725.5};

WidgetConfig widget_config(std::string id) {
  WidgetConfig config;
  config.id = std::move(id);
  return config;
}

// Chrome spelling of one duration input; deterministic, locale-free, and
// byte-identical to the Python twin's ascii_seconds().
std::string ascii_seconds(double seconds) {
  const double integral = std::trunc(seconds);
  const int tenth =
      static_cast<int>(std::lround((seconds - integral) * 10.0));
  const std::string whole =
      std::to_string(static_cast<long long>(integral));
  if (tenth == 0) {
    return whole + "s";
  }
  return whole + "." + std::to_string(tenth) + "s";
}

// The composed wall plus the handles the section walk switches. The
// formatters reference the chains and service, so declaration order keeps
// the members alive longer than the formatters.
class Wall {
public:
  Wall()
      : en_(en_chain_, service_, Locale()),
        pt_(pt_chain_, service_, Locale::parse("pt-BR")),
        ja_(ja_chain_, service_, Locale::parse("ja")),
        shipped_(avui::messages::english_chain(),
                  avui::messages::localization_service(), Locale()) {
    compose();
  }

  std::unique_ptr<Widget> root;
  std::vector<Frame*> section_frames; // the tree owns the frames
  std::string builtin_summary;
  std::string demo_summary;

private:
  AsciiLocalization service_;
  CatalogChain en_chain_{std::vector<Catalog>{
      Catalog::from_json_text(kEnCatalogJson)}};
  CatalogChain pt_chain_{std::vector<Catalog>{
      Catalog::from_json_text(kPtCatalogJson),
      Catalog::from_json_text(kEnCatalogJson)}};
  CatalogChain ja_chain_{std::vector<Catalog>{
      Catalog::from_json_text(kJaCatalogJson),
      Catalog::from_json_text(kEnCatalogJson)}};
  Formatter en_;
  Formatter pt_;
  Formatter ja_;
  Formatter shipped_;

  std::unique_ptr<Frame> framed(std::string id, std::string title,
                               std::unique_ptr<Widget> child) {
    auto frame = std::make_unique<Frame>(widget_config(std::move(id)));
    frame->set_title(std::move(title));
    frame->set_padding(1);
    frame->add_child(std::move(child));
    return frame;
  }

  std::unique_ptr<TextView> view(std::string id) {
    return std::make_unique<TextView>(widget_config(std::move(id)));
  }

  std::unique_ptr<Frame> card(const std::string& tag,
                             const std::string& provenance) {
    const std::string greeting =
        (tag == "en" ? en_ : tag == "pt-BR" ? pt_ : ja_)
            .format("example.hello.greeting")
            .text;
    auto holder = view("card-view-" + tag);
    holder->set_text(greeting + "\n" + provenance);
    auto frame = std::make_unique<Frame>(widget_config("card-" + tag));
    frame->set_title(tag);
    frame->set_padding(1);
    frame->add_child(std::move(holder));
    return frame;
  }

  std::unique_ptr<Frame> greetings_frame() {
    const std::string fallback_en =
        "fallback en: " + pt_.format("example.hello.farewell").text;
    auto cards = std::make_unique<Grid>(widget_config("cards"));
    cards->set_columns(
        {Length::fr(1), Length::fr(1), Length::fr(1)});
    cards->set_placements(
        {GridPlacement{0, 0}, GridPlacement{0, 1}, GridPlacement{0, 2}});
    cards->add_child(card("en", "catalog: avui.example.hello"));
    cards->add_child(card("pt-BR", fallback_en));
    cards->add_child(card("ja", fallback_en));
    return framed("i18n-greetings", kSections[0].title, std::move(cards));
  }

  std::unique_ptr<Frame> plural_frame() {
    auto holder = view("plural-view");
    std::vector<std::string> lines;
    lines.push_back(
        "shipped: cli.items.selected · demo: example.hello.unread");
    for (int count : kPluralCounts) {
      lines.push_back(
          "en     " + std::to_string(count) + " -> " +
          shipped_.format_plural("cli.items.selected", count,
                                {{"count", Argument::number(count)}})
              .text);
    }
    for (int count : kPluralCounts) {
      lines.push_back(
          "pt-BR  " + std::to_string(count) + " -> " +
          pt_.format_plural("example.hello.unread", count,
                            {{"count", Argument::number(count)}})
              .text);
    }
    lines.push_back(
        "ja     4 -> " +
        ja_.format_plural("example.hello.unread", 4,
                          {{"count", Argument::number(4)}})
            .text);
    holder->set_text(join_lines(lines));
    return framed("i18n-plural", kSections[1].title, std::move(holder));
  }

  std::unique_ptr<Frame> duration_frame() {
    auto holder = view("duration-view");
    std::vector<std::string> lines;
    lines.push_back(
        "shipped: core.operation.duration · demo: example.hello.sync");
    for (double seconds : kDurations) {
      lines.push_back(
          "en     " + ascii_seconds(seconds) + " -> " +
          avui::messages::translate(
              "core.operation.duration",
              {{"elapsed", Argument::duration(seconds)}})
              .text);
    }
    lines.push_back(
        "pt-BR  330s -> " +
        pt_.format("example.hello.sync",
                  {{"elapsed", Argument::duration(330.0)}})
            .text);
    lines.push_back(
        "ja     90s -> " +
        ja_.format("example.hello.sync",
                  {{"elapsed", Argument::duration(90.0)}})
            .text);
    holder->set_text(join_lines(lines));
    return framed("i18n-duration", kSections[2].title,
                   std::move(holder));
  }

  std::unique_ptr<Frame> ascii_frame() {
    auto holder = view("ascii-view");
    const Locale c = Locale::c();
    const std::string raw_pt = pt_.format("example.hello.greeting").text;
    const std::string raw_ja = ja_.format("example.hello.greeting").text;
    const std::vector<std::string> lines = {
        "raw pt-BR: " + raw_pt,
        "raw ja:    " + raw_ja,
        "fold pt:   " + avui::i18n::ascii_fold(raw_pt),
        "fold ja:   " + avui::i18n::ascii_fold(raw_ja),
        "locale c:  tag=" + c.to_tag() +
            " (ascii-degraded LC_ALL=C model)",
    };
    holder->set_text(join_lines(lines));
    return framed("i18n-ascii", kSections[3].title, std::move(holder));
  }

  static std::string join_lines(const std::vector<std::string>& lines) {
    std::string joined;
    for (std::size_t index = 0; index < lines.size(); ++index) {
      if (index > 0) {
        joined += '\n';
      }
      joined += lines[index];
    }
    return joined;
  }

  void compose() {
    auto dock_root = std::make_unique<Dock>(widget_config("root"));
    auto title = std::make_unique<Label>(widget_config("title"));
    title->set_text(kHeader);
    title->set_align(LabelAlign::Center);

    // One fill track per child position: whichever single section is
    // visible stretches to the full wall height.
    auto sections =
        std::make_unique<Stack>(widget_config("sections"), Axis::Vertical);
    sections->set_tracks(
        std::vector<Length>(kSections.size(), Length::fill()));
    std::vector<std::unique_ptr<Frame>> frames;
    frames.push_back(greetings_frame());
    frames.push_back(plural_frame());
    frames.push_back(duration_frame());
    frames.push_back(ascii_frame());
    for (std::size_t index = 0; index < frames.size(); ++index) {
      Frame* raw = frames[index].get();
      // One visible section at a time: the collapsed frames leave layout
      // entirely, so the visible one fills the wall.
      raw->set_visibility(index == 0 ? Visibility::VISIBLE
                                     : Visibility::COLLAPSED);
      sections->add_child(std::move(frames[index]));
      section_frames.push_back(raw);
    }

    auto status = std::make_unique<StatusBar>(widget_config("status"));
    status->set_fields(nlohmann::json::array({
        nlohmann::json{{"id", "view"},
                        {"text", "i18n hello"},
                        {"width", "auto"}},
        nlohmann::json{{"id", "wall"},
                        {"text", "3 locales · avui.catalog/v1"},
                        {"width", "flex"}},
        nlohmann::json{{"id", "engine"},
                        {"text", "headless transaction"},
                        {"width", "auto"},
                        {"align", "right"}},
    }));

    dock_root->set_edges({DockEdge::Top, DockEdge::Fill, DockEdge::Bottom});
    dock_root->set_extents(
        {Length::cells(1), Length::fill(), Length::cells(1)});
    dock_root->add_child(std::move(title));
    dock_root->add_child(std::move(sections));
    dock_root->add_child(std::move(status));
    root = std::move(dock_root);

    const Catalog& builtin = avui::messages::english_catalog();
    builtin_summary = "builtin: " + builtin.catalog_id() + " · " +
                       std::to_string(builtin.size()) + " messages · " +
                       builtin.language();
    demo_summary =
        "demo: avui.example.hello · locales en, pt-BR, ja"
        " · service AsciiLocalization";
  }
};

std::optional<std::string> read_fixture() {
  const std::string path =
      std::string(AVUI_EXAMPLES_FIXTURES_DIR) +
      "/i18n-hello-frame.txt";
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
  std::cerr << "i18n hello output differs from fixture: "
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

std::string render_wall() {
  VirtualClock clock;
  avui::backend::HeadlessBackend backend{
      avui::backend::HeadlessBackend::Config{{120, 30}}};
  backend.initialize();
  avui::Application app{"avui-i18n-hello", clock};
  avui::render::FramePipeline pipeline{backend, clock};
  LayoutEngine layout{LayoutEngine::Config{4, std::nullopt}};
  avui::tags::TagIndex tag_index;
  avui::style::StyleEngine styles{
      avui::style::load_builtin_theme(
          avui::style::builtin_theme_names().front()),
      backend.capabilities()};
  EventEmitter emitter{[&] { return app.next_sequence(); }, clock,
                       "avui-i18n-hello"};
  avui::commands::CommandRegistry commands{emitter};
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
  config.parent_scope = &app.root_scope();
  config.address_prefix = kAddressPrefix;
  WidgetTree tree{std::move(config)};
  pipeline.set_sequence_source([&] { return app.next_sequence(); });
  pipeline.set_style_engine(&styles);
  router.set_focus_manager(&focus);

  Wall wall;
  Widget& root_ref = tree.mount_root(std::move(wall.root));
  pipeline.set_layout_root(&root_ref, &layout);
  app.drain(4096);

  std::string output = kHeader + "\n\n";
  for (std::size_t index = 0; index < kSections.size(); ++index) {
    if (index > 0) {
      wall.section_frames[index - 1]->set_visibility(
          Visibility::COLLAPSED);
      wall.section_frames[index]->set_visibility(Visibility::VISIBLE);
      app.drain(4096);
      clock.advance_ms(1000);
      app.drain(4096);
    }
    const std::optional<avui::render::FrameMetrics> metrics =
        pipeline.render_frame();
    if (!metrics.has_value() || !metrics->commit_succeeded) {
      throw std::runtime_error(
          "i18n hello frame did not commit at " +
          kSections[index].header);
    }
    if (index > 0) {
      output += "\n\n";
    }
    output += "=== i18n: " + kSections[index].header + " ===\n";
    output += backend.plain_text();
  }
  output += "\n\n";
  output += wall.builtin_summary + "\n" + wall.demo_summary + "\n";
  backend.shutdown();
  return output;
}

} // namespace

int main() {
  std::string actual;
  try {
    actual = render_wall();
  } catch (const std::exception& error) {
    std::cerr << "i18n hello failed: " << error.what() << "\n";
    return 1;
  }
  const std::optional<std::string> fixture = read_fixture();
  if (!fixture.has_value()) {
    std::cerr << "i18n hello fixture is missing or empty under "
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
