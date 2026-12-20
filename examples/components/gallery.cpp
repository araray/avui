// Run a named component or the entire catalogue against the installed C++ SDK.
#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/control/approval.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/engine.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/style/engine.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_approval.hpp>
#include <avui/widgets/agent_composer.hpp>
#include <avui/widgets/agent_diff_view.hpp>
#include <avui/widgets/agent_graph.hpp>
#include <avui/widgets/agent_tool_inspector.hpp>
#include <avui/widgets/agent_transcript.hpp>
#include <avui/widgets/button.hpp>
#include <avui/widgets/canvas_widget.hpp>
#include <avui/widgets/choice_surfaces.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/form_controls.hpp>
#include <avui/widgets/label.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/markdown_view.hpp>
#include <avui/widgets/progress_bar.hpp>
#include <avui/widgets/status_surfaces.hpp>
#include <avui/widgets/table.hpp>
#include <avui/widgets/text_area.hpp>
#include <avui/widgets/text_input.hpp>
#include <avui/widgets/text_view.hpp>
#include <avui/widgets/tree_view.hpp>
#include <iostream>
#include <memory>

namespace {
using namespace avui;
using namespace avui::widgets;
using layout::DockEdge;
using layout::Length;
WidgetConfig config(std::string id) {
  WidgetConfig c;
  c.id = std::move(id);
  return c;
}
std::unique_ptr<Label> caption(std::string id, std::string text) {
  auto v = std::make_unique<Label>(config(std::move(id)));
  v->set_text(std::move(text));
  return v;
}

std::string render_sample(const std::string &name) {
  Size size{58, 14};
  if (name == "agent-approval")
    size = {80, 26};
  if (name == "agent-tool-inspector")
    size = {108, 6};
  if (name == "frame" || name == "split" || name == "dock" ||
      name == "scroll-view")
    size = {54, 7};
  backend::HeadlessBackend::Config screenConfig{size};
  auto profile = backend::HeadlessBackend(screenConfig).capabilities();
  profile.color.level = ColorLevel::TrueColor;
  backend::HeadlessBackend screen{screenConfig, profile};
  screen.initialize();
  VirtualClock clock;
  Application app{"gallery", clock};
  render::FramePipeline pipeline{screen, clock};
  style::StyleEngine engine{style::load_builtin_theme("avui-default"),
                            screen.capabilities()};
  pipeline.set_style_engine(&engine);
  layout::LayoutEngine layoutEngine{
      layout::LayoutEngine::Config{4, std::nullopt}};
  EventEmitter events{[&] { return app.next_sequence(); }, clock, "gallery"};
  commands::CommandRegistry commands{events};
  focus::FocusManager focus{events};
  events::Router router{events, commands};
  router.set_focus_manager(&focus);
  router.set_view_id_provider([] { return std::string("main"); });
  control::ApprovalRegistry approvals{"avui://app/demo", app.scheduler(),
                                      events};
  WidgetTree::Config cfg;
  cfg.queue = &app.queue();
  cfg.scheduler = &app.scheduler();
  cfg.commands = &commands;
  cfg.focus = &focus;
  cfg.router = &router;
  cfg.pipeline = &pipeline;
  cfg.style_engine = &engine;
  cfg.layout_engine = &layoutEngine;
  cfg.emitter = &events;
  std::unique_ptr<data::TableModel> songs;
  WidgetTree tree{std::move(cfg)};
  tree.attach_approval_services(&approvals, nullptr);
  std::unique_ptr<Widget> root;
  std::function<void()> after;
  if (name == "label") {
    auto item = std::make_unique<Label>(config("sample"));
    auto &v = *item;
    v.set_text("Bom dia, Porto Alegre!");
    root = std::move(item);
  }
  if (name == "button") {
    auto item = std::make_unique<Button>(config("sample"));
    auto &v = *item;
    v.set_text("Play next track");
    root = std::move(item);
  }
  if (name == "checkbox") {
    auto item = std::make_unique<Checkbox>(config("sample"));
    auto &v = *item;
    v.set_label("Pack the picnic basket");
    v.set_checked(true);
    root = std::move(item);
  }
  if (name == "toggle") {
    auto item = std::make_unique<Toggle>(config("sample"));
    auto &v = *item;
    v.set_label("Radio Sul");
    v.set_checked(true);
    root = std::move(item);
  }
  if (name == "radio-group") {
    auto item = std::make_unique<RadioGroup>(config("sample"));
    auto &v = *item;
    v.set_options({{"tea", "Mate"}, {"juice", "Orange juice"}});
    v.set_value("juice");
    root = std::move(item);
  }
  if (name == "text-input") {
    auto item = std::make_unique<TextInput>(config("sample"));
    auto &v = *item;
    v.set_placeholder("Station name");
    v.set_value("Rádio Guaíba");
    root = std::move(item);
  }
  if (name == "text-area") {
    auto item = std::make_unique<TextArea>(config("sample"));
    auto &v = *item;
    v.set_line_numbers(true);
    v.set_text("Things for the trail\nWater, map, bergamotas\nMeet at the pier "
               "at 09:00");
    root = std::move(item);
  }
  if (name == "text-view") {
    auto item = std::make_unique<TextView>(config("sample"));
    auto &v = *item;
    v.set_text("08:15   Opened the studio\n08:18   Tuned to Radio Sul\n08:20   "
               "On air!");
    root = std::move(item);
  }
  if (name == "markdown-view") {
    auto item = std::make_unique<markdown_view>(config("sample"));
    auto &v = *item;
    v.set_markdown("# Weekend in the south\n\n* Bring **fruit**\n* Take the "
                   "ferry\n\n`meet 09:00`");
    root = std::move(item);
  }
  if (name == "progress-bar") {
    auto item = std::make_unique<ProgressBar>(config("sample"));
    auto &v = *item;
    v.set_range(0, 12);
    v.set_value(9);
    v.set_label("Mixing 9 of 12");
    root = std::move(item);
  }
  if (name == "status-bar") {
    auto item = std::make_unique<StatusBar>(config("sample"));
    auto &v = *item;
    v.set_fields({{{"id", "track"},
                   {"text", "Side A  /  Doce de sol"},
                   {"width", "flex"}},
                  {{"id", "time"},
                   {"text", "02:31"},
                   {"width", "auto"},
                   {"align", "right"}}});
    root = std::move(item);
  }
  if (name == "frame") {
    auto item = std::make_unique<Frame>(config("sample"));
    auto &v = *item;
    v.set_title("Vinyl club");
    v.set_footer("Side B");
    v.set_padding(1);
    v.add_child(caption("artist", "Samba lunar"));
    root = std::move(item);
  }
  if (name == "stack") {
    auto item = std::make_unique<Stack>(config("sample"));
    auto &v = *item;
    v.set_gap(1);
    v.add_child(caption("first", "01  Dawn at the pier"));
    v.add_child(caption("second", "02  Sunset in the hills"));
    root = std::move(item);
  }
  if (name == "flex") {
    auto item = std::make_unique<Flex>(config("sample"));
    auto &v = *item;
    v.set_gap(2);
    v.add_child(caption("track", "Track"));
    v.add_child(caption("artist", "Artist"));
    v.add_child(caption("time", "Time"));
    v.set_items({{2}, {1}, {}});
    root = std::move(item);
  }
  if (name == "grid") {
    auto item = std::make_unique<Grid>(config("sample"));
    auto &v = *item;
    v.set_columns({Length::cells(18), Length::fill()});
    v.set_rows({Length::cells(2), Length::cells(2)});
    v.add_child(caption("n", "North  /  24 C"));
    v.add_child(caption("e", "East  /  22 C"));
    v.add_child(caption("s", "South  /  20 C"));
    v.add_child(caption("w", "West  /  29 C"));
    v.set_placements({{0, 0}, {0, 1}, {1, 0}, {1, 1}});
    root = std::move(item);
  }
  if (name == "dock") {
    auto item = std::make_unique<Dock>(config("sample"));
    auto &v = *item;
    v.set_edges({DockEdge::Top, DockEdge::Bottom, DockEdge::Fill});
    v.set_extents({Length::cells(1), Length::cells(1), Length::fill()});
    v.add_child(caption("title", "ORLA"));
    v.add_child(caption("footer", "Last boat  18:30"));
    v.add_child(caption("body", "  Cais  >  Centro  >  Cristal"));
    root = std::move(item);
  }
  if (name == "split") {
    auto item = std::make_unique<SplitPane>(config("sample"));
    auto &v = *item;
    v.set_weights({1, 2});
    v.add_child(caption("item", "01  Pampa"));
    v.add_child(caption("preview", "A walk in the morning sun"));
    root = std::move(item);
  }
  if (name == "overlay") {
    auto item = std::make_unique<Overlay>(config("sample"));
    auto &v = *item;
    v.add_child(caption("base", "Street market ............................"));
    v.add_child(caption("badge", "[ Open now ]"));
    v.set_placements({{{0, 0}, {46, 1}}, {{22, 0}, {12, 1}}});
    root = std::move(item);
  }
  if (name == "tabs") {
    auto item = std::make_unique<Tabs>(config("sample"));
    auto &v = *item;
    v.add_child(caption("first", "Sunrise at the pier"));
    v.add_child(caption("second", "Now playing   /   Samba lunar"));
    v.set_active_index(1);
    root = std::move(item);
  }
  if (name == "scroll-view") {
    auto item = std::make_unique<ScrollView>(config("sample"));
    auto &v = *item;
    auto list = std::make_unique<Stack>(config("stations"));
    for (int i = 1; i <= 20; ++i) {
      auto id = std::to_string(i);
      list->add_child(caption("stop-" + id, "Stop " +
                                                std::string(i < 10 ? "0" : "") +
                                                id + "   Tram line B"));
    }
    v.add_child(std::move(list));
    root = std::move(item);
  }
  if (name == "list-view") {
    auto item = std::make_unique<ListView>(config("sample"));
    auto &v = *item;
    v.model().replace_all(
        {{{"id", "b"}, {"label", "Bergamota"}, {"text", "Bergamota"}},
         {{"id", "p"}, {"label", "Pitanga"}, {"text", "Pitanga"}},
         {{"id", "g"}, {"label", "Goiaba"}, {"text", "Goiaba"}}});
    root = std::move(item);
  }
  if (name == "table") {
    songs = std::make_unique<data::TableModel>(
        "mixes", "name",
        std::vector<data::ColumnMeta>{
            {"name", "string", "fixed(19)", true, true},
            {"bpm", "int", "fixed(7)", true, true}});
    auto item = std::make_unique<Table>(config("sample"), *songs);
    auto &v = *item;
    v.model().apply_merge({{{"name", "Samba lunar"}, {"bpm", 106}},
                           {{"name", "Vem dançar"}, {"bpm", 122}}},
                          data::MergePolicy::Replace);
    root = std::move(item);
  }
  if (name == "tree-view") {
    auto item = std::make_unique<TreeView>(config("sample"));
    auto &v = *item;
    std::string error;
    auto &m = v.model();
    if (!m.add_node({{"id", "albums"}, {"label", "Albums"}}, nullptr, error) ||
        !m.add_node({{"id", "jazz"}, {"label", "Jazz at the pier"}}, "albums",
                    error) ||
        !m.add_node({{"id", "pop"}, {"label", "Pop tropical"}}, "albums",
                    error))
      throw std::runtime_error(error);
    v.expand("albums");
    root = std::move(item);
  }
  if (name == "select") {
    auto item = std::make_unique<Select>(config("sample"));
    auto &v = *item;
    v.model().replace_all({{{"id", "lake"}, {"label", "Lake"}},
                           {{"id", "hill"}, {"label", "Hill"}}});
    v.set_placeholder("Trail");
    after = [&v] { v.open_popup(); };
    root = std::move(item);
  }
  if (name == "menu") {
    auto item = std::make_unique<Menu>(config("sample"));
    auto &v = *item;
    v.model().replace_all({{{"id", "save"}, {"label", "Save mix"}},
                           {{"id", "new"}, {"label", "New mix"}}});
    after = [&v] { v.open_popup(); };
    root = std::move(item);
  }
  if (name == "command-palette") {
    auto item = std::make_unique<CommandPalette>(config("sample"));
    auto &v = *item;
    v.model().replace_all({{{"id", "shuffle"}, {"label", "Shuffle tracks"}},
                           {{"id", "show"}, {"label", "Show queue"}}});
    after = [&v] { v.open_popup(); };
    root = std::move(item);
  }
  if (name == "dialog") {
    auto item = std::make_unique<Dialog>(config("sample"));
    auto &v = *item;
    v.set_title("Vinyl club");
    v.set_body("Keep this record in your collection?");
    v.set_actions({{{"label", "Keep"}, {"role", "default"}},
                   {{"label", "Cancel"}, {"role", "cancel"}}});
    after = [&v] { v.open(); };
    root = std::move(item);
  }
  if (name == "notification-center") {
    auto item = std::make_unique<NotificationCenter>(config("sample"));
    auto &v = *item;
    after = [&v] {
      NotificationRequest r;
      r.message = "Saved 12 tracks";
      r.title = "Mix ready";
      v.post(r);
    };
    root = std::move(item);
  }
  if (name == "canvas") {
    auto item = std::make_unique<CanvasWidget>(config("sample"));
    auto &v = *item;
    v.set_paint_callback([](Painter &p, const CanvasRenderContext &) {
      int x = 0;
      for (int height : {2, 3, 4, 2, 5, 4, 1, 3, 4, 2, 1, 3, 2, 5, 3, 2}) {
        for (int y = 0; y < height; ++y) {
          Style s;
          s.fg = y >= 3 ? Color::rgb(255, 185, 55) : Color::rgb(80, 233, 197);
          p.put({x, 4 - y}, "█", 1, s);
        }
        x += 2;
      }
    });
    root = std::move(item);
  }
  if (name == "agent-graph") {
    auto item = std::make_unique<AgentGraph>(config("sample"));
    auto &v = *item;
    AgentGraphNode plan{"plan", "Plan a picnic"}, pack{"pack", "Pack lunch"};
    plan.state = AgentTaskState::Succeeded;
    pack.state = AgentTaskState::Running;
    pack.dependencies = {"plan"};
    std::string error;
    if (!v.model().add_node(plan, error) || !v.model().add_node(pack, error))
      throw std::runtime_error(error);
    root = std::move(item);
  }
  if (name == "agent-composer") {
    auto item = std::make_unique<AgentComposer>(config("sample"));
    auto &v = *item;
    v.set_text("Plan a day trip by ferry.\nStart at the public market.");
    root = std::move(item);
  }
  if (name == "agent-transcript") {
    auto item = std::make_unique<AgentTranscript>(config("sample"));
    auto &v = *item;
    v.model().append_block(TranscriptRole::User, "Where do we meet?", 0);
    v.model().append_block(TranscriptRole::Assistant,
                           "By the pier, at sunrise.", 300);
    root = std::move(item);
  }
  if (name == "agent-diff-view") {
    auto item = std::make_unique<AgentDiffView>(config("sample"));
    auto &v = *item;
    v.model().load_unified(
        "--- a/set.txt\n+++ b/set.txt\n@@ -1 +1 @@\n-Morning\n+Sunrise\n",
        "set.txt", "mix-1");
    root = std::move(item);
  }
  if (name == "agent-tool-inspector") {
    auto item = std::make_unique<AgentToolInspector>(config("sample"));
    auto &v = *item;
    v.model().begin_call("c1", "playlist", "music.list",
                         nlohmann::json::object(), "trace-1", 100);
    v.model().append_stdout("c1", "12 tracks");
    v.model().finish_call("c1", ToolCallStatus::Succeeded, 155);
    root = std::move(item);
  }
  if (name == "agent-approval") {
    auto item = std::make_unique<AgentApproval>(config("sample"));
    after = [&approvals] {
      using namespace avui::control;
      ApprovalRequest r;
      r.identifier = "export";
      r.capability = "filesystem.write";
      r.operation = "save-mix";
      r.target = "avui://app/demo/view/main/widget/editor";
      r.arguments = {{"path", "mix.txt"}};
      r.origin = {ApprovalOriginKind::External,
                  "radio",
                  "1.0",
                  "stdio",
                  "mcp",
                  "local-process"};
      r.risk = ApprovalRisk::High;
      r.trace_id = "mix-1";
      r.consequences = "Write a playlist to disk";
      r.timeout_ms = 60000;
      approvals.create(r);
    };
    root = std::move(item);
  }
  if (!root)
    throw std::runtime_error("Unknown page: " + name);
  std::function<void(Widget &, size_t)> tint = [&](Widget &widget, size_t n) {
    const Color colors[] = {
        Color::rgb(255, 210, 107), Color::rgb(106, 235, 209),
        Color::rgb(255, 147, 123), Color::rgb(158, 195, 255)};
    Style s;
    s.fg = colors[n % 4];
    widget.set_instance_style(s);
    for (size_t i = 0; i < widget.child_count(); ++i)
      if (auto *child = dynamic_cast<Widget *>(widget.child(i)))
        tint(*child, n + i + 1);
  };
  tint(*root, 0);
  auto &view = tree.mount_root(std::move(root));
  app.queue().drain();
  focus::ScopeConfig scope;
  scope.id = "main";
  scope.root = &view;
  focus.push_scope(std::move(scope), "demo");
  if (after)
    after();
  app.queue().drain();
  auto frame = pipeline.render_frame();
  if (!frame || !frame->commit_succeeded)
    throw std::runtime_error("Frame commit failed");
  auto text = screen.plain_text();
  tree.shutdown_unmount_all();
  screen.shutdown();
  if (text.find_first_not_of(" \n\t") == std::string::npos)
    throw std::runtime_error("Empty frame");
  return text;
}
} // namespace
int main(int argc, char **argv) {
  bool failed = false;
  auto show = [&](std::string name) {
    try {
      auto text = render_sample(name);
      std::cout << "--- " << name << " ---\n" << text << "\n";
    } catch (const std::exception &e) {
      std::cerr << name << ": " << e.what() << "\n";
      failed = true;
    }
  };
  if (argc == 2 && std::string(argv[1]) != "all")
    show(argv[1]);
  else
    for (auto name : {"label",
                      "button",
                      "checkbox",
                      "toggle",
                      "radio-group",
                      "text-input",
                      "text-area",
                      "text-view",
                      "markdown-view",
                      "progress-bar",
                      "status-bar",
                      "frame",
                      "stack",
                      "flex",
                      "grid",
                      "dock",
                      "split",
                      "overlay",
                      "tabs",
                      "scroll-view",
                      "list-view",
                      "table",
                      "tree-view",
                      "select",
                      "menu",
                      "command-palette",
                      "dialog",
                      "notification-center",
                      "canvas",
                      "agent-graph",
                      "agent-composer",
                      "agent-transcript",
                      "agent-diff-view",
                      "agent-tool-inspector",
                      "agent-approval"})
      show(name);
  return failed ? 1 : 0;
}
