// Focused tests for the dev-inspector projections and widget:
// AVUI-OBS-011 (nine synchronized views), AVUI-OBS-012 (tag-query filtering,
// hit-test selection), AVUI-OBS-013 (why-explanations), AVUI-OBS-014 +
// AVUI-CTL-011 (reads through the ordinary control envelope), AVUI-CTL-024
// (session oversight), and bounded-everything flood behavior.

#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/inspector.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/control/session.hpp>

#include <gtest/gtest.h>

#include <avui/backend/capabilities.hpp>
#include <avui/data/binding.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/models.hpp>
#include <avui/data/providers.hpp>
#include <avui/events/node.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/observability/session.hpp>
#include <avui/observability/telemetry.hpp>
#include <avui/render/style.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/diagnostics.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/widget.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/dev_inspector.hpp>

namespace {

using namespace avui;

avui::control::ControlEnvelope
envelope(std::string method, std::string target,
         nlohmann::json arguments = nullptr, std::string id = "request-1",
         std::optional<std::string> session_id = std::nullopt,
         std::optional<std::string> token = std::nullopt) {
  if (arguments.is_null()) {
    arguments = nlohmann::json::object();
  }
  nlohmann::json document = {
      {"envelope", "avui.control/v1"},     {"id", id},
      {"method", std::move(method)},       {"target", std::move(target)},
      {"arguments", std::move(arguments)}, {"traceId", "trace-" + id}};
  if (session_id) {
    document["sessionId"] = *session_id;
  }
  if (token) {
    document["capabilityToken"] = *token;
  }
  return avui::control::ControlEnvelope::from_json(document);
}

style::StylePatch fg_patch(int r, int g, int b) {
  style::StylePatch patch;
  patch.fg = style::ColorRef{Color::rgb(r, g, b), std::nullopt};
  return patch;
}

class InspectorFixture : public ::testing::Test {
protected:
  InspectorFixture()
      : application("demo", clock), providers(application), models(application),
        bindings(application,
                 data::BindingContext{&providers, &models, nullptr}),
        event_sequence(0),
        emitter([this] { return ++event_sequence; }, clock, "inspector-test"),
        commands(emitter), focus(emitter), router(emitter, commands),
        observability(observability::ObservabilityConfig{}, &clock),
        invalidations(1024), diagnostics(application, nullptr, &providers,
                                         &observability, &invalidations),
        audit(control::AuditLogOptions{}),
        approvals("avui://app/demo", application.scheduler(), emitter),
        sessions("avui://app/demo", application.scheduler(), emitter,
                 control::SessionRegistry::EventSink{}, &approvals) {
    application.views().add("main");
    for (const char *type : {"Stack", "Label", "DevInspector"}) {
      EXPECT_TRUE(tags.types().register_type(type));
    }
    style::Theme theme;
    theme.name = "inspector-test";
    theme.version = "1.0.0";
    theme.class_rules.push_back(
        style::ClassRule{"label", fg_patch(2, 3, 4), {}});
    const auto compiled = style::compile_theme(theme, &tags.types());
    engine = std::make_unique<style::StyleEngine>(compiled.theme.value(),
                                                  backend::CapabilityProfile{});
    WidgetTree::Config config;
    config.queue = &application.queue();
    config.tag_index = &tags;
    config.focus = &focus;
    config.router = &router;
    config.style_engine = engine.get();
    config.address_prefix = "avui://app/demo/view/main/widget/";
    config.invalidation_sink = [this](const char *klass, const Widget &widget) {
      invalidations.record(klass, std::string(widget.id()));
    };
    tree = std::make_unique<WidgetTree>(config);
    auto root = std::make_unique<Widget>(widget_config("root", "Stack"));
    root->set_focusable(true);
    auto child = std::make_unique<Widget>(widget_config("child", "Label"));
    child->set_focusable(true);
    child->assign_tag("prod", tags::Provenance::Code);
    child_widget = child.get();
    root->add_child(std::move(child));
    auto inspector_widget = std::make_unique<widgets::DevInspectorWidget>(
        widget_config("inspector", "DevInspector"));
    inspector = inspector_widget.get();
    root->add_child(std::move(inspector_widget));
    tree->mount_root(std::move(root));
    application.queue().drain(4096);
    data::ProviderConfig provider_config;
    provider_config.id = "feed";
    providers.add(std::make_unique<data::StaticProvider>(
        std::move(provider_config), nlohmann::json{{"value", 1}}));
    control::DevInspectorSources sources;
    sources.providers = &providers;
    sources.models = &models;
    sources.bindings = &bindings;
    sources.tags = &tags;
    sources.diagnostics = &diagnostics;
    sources.observability = &observability;
    sources.audit = &audit;
    sources.sessions = &sessions;
    sources.approvals = &approvals;
    model = std::make_unique<control::DevInspectorModel>(application, *tree,
                                                         sources);
    inspector->set_model(model.get());
    resolver = std::make_shared<control::RuntimeControlObjectResolver>(
        application, *tree, "main",
        control::RuntimeControlObjectSources{
            &providers, &models, &bindings, &commands, &tags, nullptr,
            &approvals, &sessions, nullptr, nullptr, nullptr, nullptr});
    dispatcher = std::make_unique<control::ControlDispatcher>(
        application.queue(), application.scheduler(), resolver, &sessions,
        &approvals, &audit);
  }

  void TearDown() override {
    dispatcher->close();
    providers.shutdown();
    sessions.close();
    approvals.close();
    audit.close();
    tree.reset();
    application.queue().drain(4096);
  }

  static WidgetConfig widget_config(std::string id, std::string type_name) {
    WidgetConfig config;
    config.id = std::move(id);
    config.type_name = std::move(type_name);
    return config;
  }

  static std::string canvas_text(const Canvas &canvas, const Size &size) {
    std::string text;
    for (int y = 0; y < size.height; ++y) {
      for (int x = 0; x < size.width; ++x) {
        text += canvas.cell(Point{x, y}).grapheme;
      }
    }
    return text;
  }

  control::ControlOutcome submit(control::ControlEnvelope envelope_value) {
    std::vector<control::ControlOutcome> outcomes;
    EXPECT_TRUE(dispatcher->submit(
        envelope_value, [&outcomes](control::ControlOutcome outcome) {
          outcomes.push_back(std::move(outcome));
        }));
    application.queue().drain(4096);
    EXPECT_EQ(outcomes.size(), 1U);
    return outcomes.front();
  }

  VirtualClock clock;
  Application application;
  data::ProviderManager providers;
  data::ModelRegistry models;
  data::BindingEngine bindings;
  std::uint64_t event_sequence = 0;
  EventEmitter emitter;
  commands::CommandRegistry commands;
  focus::FocusManager focus;
  events::Router router;
  observability::ObservabilitySession observability;
  runtime::InvalidationDiagnostics invalidations;
  runtime::RuntimeDiagnostics diagnostics;
  control::AuditLog audit;
  control::ApprovalRegistry approvals;
  control::SessionRegistry sessions;
  tags::TagIndex tags;
  std::unique_ptr<style::StyleEngine> engine;
  std::unique_ptr<WidgetTree> tree;
  Widget *child_widget = nullptr;
  widgets::DevInspectorWidget *inspector = nullptr;
  std::unique_ptr<control::DevInspectorModel> model;
  std::shared_ptr<control::RuntimeControlObjectResolver> resolver;
  std::unique_ptr<control::ControlDispatcher> dispatcher;
};

TEST_F(InspectorFixture, SnapshotContainsAllNineViews) {
  const auto snapshot = model->node_views("child");
  ASSERT_EQ(snapshot.selected_id, "child");
  ASSERT_EQ(snapshot.tree.size(), 3U);
  EXPECT_EQ(snapshot.tree[1].identifier, "child");
  EXPECT_EQ(snapshot.tree[1].widget_type, "Label");
  ASSERT_EQ(snapshot.tags.size(), 3U);
  EXPECT_EQ(snapshot.tree[1].tags.size(), 2U);
  ASSERT_EQ(snapshot.styles.size(), 1U);
  EXPECT_EQ(snapshot.styles[0].why.widget_id, "child");
  EXPECT_FALSE(snapshot.styles[0].why.precedence.empty());
  ASSERT_EQ(snapshot.focus.size(), 1U);
  EXPECT_TRUE(snapshot.focus[0].focusable);
  EXPECT_EQ(snapshot.focus[0].address,
            "avui://app/demo/view/main/widget/child");
  ASSERT_EQ(snapshot.providers.size(), 1U);
  EXPECT_EQ(snapshot.providers[0].identifier, "feed");
  EXPECT_EQ(snapshot.providers[0].address, "avui://app/demo/provider/feed");
  EXPECT_TRUE(snapshot.bindings.empty());
  EXPECT_TRUE(snapshot.query_plan.is_null());
}

TEST_F(InspectorFixture, StylesWhyExplainsPrecedence) {
  const auto snapshot = model->node_views("child");
  const auto &why = snapshot.styles[0].why;
  EXPECT_EQ(why.theme, "inspector-test 1.0.0");
  ASSERT_FALSE(why.precedence.empty());
  EXPECT_EQ(why.precedence.front().origin, "defaults");
  bool class_applied = false;
  for (const auto &step : why.precedence) {
    class_applied = class_applied || step.applied;
  }
  EXPECT_TRUE(class_applied);
}

TEST_F(InspectorFixture, LayoutWhyExplainsGeometry) {
  child_widget->measure(Size{20, 4});
  child_widget->arrange(Rect{Point{0, 0}, Size{20, 4}});
  const auto snapshot = model->node_views("child");
  ASSERT_FALSE(snapshot.layout.empty());
  ASSERT_TRUE(snapshot.layout[0].why.has_value());
  EXPECT_EQ(snapshot.layout[0].why->arranged_by, "widget-inspect");
  EXPECT_NE(snapshot.layout[0].why->explanation.find("widget inspection state"),
            std::string::npos);
}

TEST_F(InspectorFixture, EventsViewReadsTraceBuffer) {
  auto context = observability.begin_trace("trace-inspector-1");
  context = observability.trace_stage(
      context, observability::TraceStage::RawInput, {{"event", "key.press"}});
  context = observability.trace_stage(
      context, observability::TraceStage::Command, {{"command", "noop"}});
  const auto snapshot = model->node_views("child");
  ASSERT_EQ(snapshot.events.size(), 2U);
  EXPECT_EQ(snapshot.events[0].trace_id, "trace-inspector-1");
  EXPECT_EQ(snapshot.events[1].stage, "raw_input");
}

TEST_F(InspectorFixture, InvalidationsViewAndVisibleEviction) {
  ASSERT_TRUE(child_widget != nullptr);
  for (int index = 0; index < 1100; ++index) {
    child_widget->assign_tag("flood", tags::Provenance::Code);
    child_widget->unassign_tag(tags::Tag::parse("flood"),
                               tags::Provenance::Code);
  }
  const auto snapshot = model->node_views("child");
  EXPECT_LE(snapshot.invalidations.size(), 1024U);
  EXPECT_GT(snapshot.invalidations_evicted, 0U);
  ASSERT_FALSE(snapshot.invalidations.empty());
  EXPECT_EQ(snapshot.invalidations.back().widget_id, "child");
}

TEST_F(InspectorFixture, TagQueryFilterNarrowsViewsAndReportsPlan) {
  const auto snapshot = model->node_views("child", "@prod");
  EXPECT_EQ(snapshot.query, "@prod");
  ASSERT_FALSE(snapshot.query_plan.is_null());
  std::size_t matched = 0;
  for (const auto &entry : snapshot.tags) {
    if (entry.matched) {
      ++matched;
      EXPECT_EQ(entry.identifier, "child");
    }
  }
  EXPECT_EQ(matched, 1U);
  const auto counter_it = snapshot.counters.find("matchedNodes");
  ASSERT_TRUE(counter_it != snapshot.counters.end());
  EXPECT_EQ(counter_it->second, 1U);
}

TEST_F(InspectorFixture, InvalidQueryRaisesStructuredError) {
  EXPECT_THROW(model->node_views("child", "(("), control::InspectorError);
  EXPECT_THROW(model->node_views("child", std::string(300, 'x')),
               control::InspectorError);
}

TEST_F(InspectorFixture, HitTestResolvesEventTarget) {
  Widget *root_widget = tree->find("root");
  ASSERT_TRUE(root_widget != nullptr);
  root_widget->measure(Size{80, 24});
  root_widget->arrange(Rect{Point{0, 0}, Size{80, 24}});
  child_widget->measure(Size{10, 2});
  child_widget->arrange(Rect{Point{0, 0}, Size{10, 2}});
  const auto selection = model->hit_test(Point{4, 1});
  EXPECT_TRUE(selection.hit);
  EXPECT_EQ(selection.origin, "base");
  EXPECT_EQ(selection.widget_id, "child");
  EXPECT_EQ(selection.address, "avui://app/demo/view/main/widget/child");
  const auto miss = model->hit_test(Point{90, 30});
  EXPECT_FALSE(miss.hit);
  EXPECT_EQ(miss.origin, "miss");
}

TEST_F(InspectorFixture, WidgetHitTestSelectionUpdatesSelection) {
  Widget *root_widget = tree->find("root");
  ASSERT_TRUE(root_widget != nullptr);
  root_widget->measure(Size{80, 24});
  root_widget->arrange(Rect{Point{0, 0}, Size{80, 24}});
  child_widget->measure(Size{10, 2});
  child_widget->arrange(Rect{Point{0, 0}, Size{10, 2}});
  EXPECT_TRUE(inspector->select_at(Point{4, 1}));
  EXPECT_EQ(inspector->selected(), "child");
  ASSERT_NE(inspector->snapshot(), nullptr);
  EXPECT_EQ(inspector->snapshot()->selected_id, "child");
}

TEST_F(InspectorFixture, InspectorStateReachableThroughEnvelopeGet) {
  const auto outcome = submit(envelope(
      "get", "avui://app/demo/view/main/widget/inspector", nullptr,
      "get-inspector", std::nullopt, std::optional<std::string>("tok")));
  ASSERT_FALSE(outcome.error.has_value()) << outcome.error->message;
  const auto inspector_state = outcome.result.value()["state"]["inspector"];
  EXPECT_EQ(inspector_state["snapshotSchema"].get<std::string>(),
            "avui.inspector/v1");
  for (const char *view :
       {"tree", "tags", "styles", "layout", "focus", "providers", "bindings",
        "events", "invalidations"}) {
    EXPECT_TRUE(inspector_state["snapshot"].contains(view)) << view;
  }
}

TEST_F(InspectorFixture, FilterSetThroughEnvelopePropertySet) {
  auto outcome = submit(
      envelope("property.set", "avui://app/demo/view/main/widget/inspector",
               {{"property", "filter"}, {"value", "@prod"}}, "set-filter",
               std::nullopt, std::optional<std::string>("tok")));
  ASSERT_FALSE(outcome.error.has_value()) << outcome.error->message;
  EXPECT_EQ(inspector->filter(), "@prod");
  outcome = submit(envelope("get", "avui://app/demo/view/main/widget/inspector",
                            nullptr, "get-filtered", std::nullopt,
                            std::optional<std::string>("tok")));
  ASSERT_FALSE(outcome.error.has_value());
  const auto snapshot =
      outcome.result.value()["state"]["inspector"]["snapshot"];
  EXPECT_EQ(snapshot["query"].get<std::string>(), "@prod");
}

TEST_F(InspectorFixture, InvalidFilterIsStructuredError) {
  const auto outcome = submit(
      envelope("property.set", "avui://app/demo/view/main/widget/inspector",
               {{"property", "filter"}, {"value", "(("}}, "set-bad-filter",
               std::nullopt, std::optional<std::string>("tok")));
  ASSERT_TRUE(outcome.error.has_value());
  EXPECT_EQ(outcome.error->code, control::ControlErrorCode::ValidationFailed);
}

TEST_F(InspectorFixture, OversightShowsIdentityVersionsGrants) {
  sessions.connect("agent-1", control::SessionAdapter::Mcp,
                   control::ClientIdentity{"agent", "1", "stdio", "same-user"},
                   "trace-connect");
  sessions.authenticate("agent-1", "trace-auth");
  sessions.activate("agent-1", {"2026-07-28"}, {}, "trace-active");
  sessions.grant("agent-1",
                 control::CapabilityGrant{control::GrantId::StateRead,
                                          "avui://app/demo/provider/*"});
  const auto snapshot = model->session_oversight();
  ASSERT_EQ(snapshot.oversight_sessions.size(), 1U);
  const auto &entry = snapshot.oversight_sessions[0];
  EXPECT_EQ(entry.identifier, "agent-1");
  EXPECT_EQ(entry.adapter, "mcp");
  EXPECT_EQ(entry.state, "ACTIVE");
  EXPECT_EQ(entry.identity_name, "agent");
  ASSERT_EQ(entry.negotiated_versions.size(), 1U);
  EXPECT_EQ(entry.negotiated_versions[0], "2026-07-28");
  ASSERT_EQ(entry.grants.size(), 1U);
  EXPECT_EQ(entry.grants[0].first, "state.read");
  EXPECT_EQ(entry.pending_approvals, 0U);
}

TEST_F(InspectorFixture, OversightShowsRecentAuditAndFailures) {
  sessions.connect("agent-2", control::SessionAdapter::Mcp,
                   control::ClientIdentity{"agent", "2", "stdio", "same-user"},
                   "trace-connect-2");
  sessions.authenticate("agent-2", "trace-auth-2");
  const auto activation =
      sessions.activate("agent-2", {"2026-07-28"}, {}, "trace-active-2");
  const auto denied = submit(
      envelope("get", "avui://app/demo/provider/feed", nullptr, "denied-read",
               std::string("agent-2"), activation.token.value));
  EXPECT_TRUE(denied.error.has_value());
  const auto snapshot = model->session_oversight();
  EXPECT_FALSE(snapshot.oversight_records.empty());
  ASSERT_EQ(snapshot.oversight_sessions.size(), 1U);
  EXPECT_GE(snapshot.oversight_sessions[0].recent_requests, 1U);
  EXPECT_GE(snapshot.oversight_sessions[0].recent_failures, 1U);
}

TEST_F(InspectorFixture, OversightActionsViaLifecycleControl) {
  sessions.connect("agent-1", control::SessionAdapter::Mcp,
                   control::ClientIdentity{"agent", "1", "stdio", "same-user"},
                   "trace-connect");
  sessions.authenticate("agent-1", "trace-auth");
  sessions.activate("agent-1", {"2026-07-28"}, {}, "trace-active");
  const auto paused = submit(
      envelope("lifecycle.control", "avui://app/demo/session/agent-1",
               {{"action", "pause"}, {"reason", "operator"}}, "pause-agent",
               std::nullopt, std::optional<std::string>("tok")));
  ASSERT_FALSE(paused.error.has_value())
      << (paused.error ? paused.error->message : "");
  EXPECT_EQ(model->session_oversight().oversight_sessions[0].state, "PAUSED");
  const auto resumed = submit(
      envelope("lifecycle.control", "avui://app/demo/session/agent-1",
               {{"action", "resume"}, {"reason", "operator"}}, "resume-agent",
               std::nullopt, std::optional<std::string>("tok")));
  ASSERT_FALSE(resumed.error.has_value());
  const auto quarantined = submit(envelope(
      "lifecycle.control", "avui://app/demo/session/agent-1",
      {{"action", "quarantine"}, {"reason", "operator"}}, "quarantine-agent",
      std::nullopt, std::optional<std::string>("tok")));
  ASSERT_FALSE(quarantined.error.has_value());
  EXPECT_EQ(model->session_oversight().oversight_sessions[0].state,
            "QUARANTINED");
}

TEST_F(InspectorFixture, TagsViewCarriesTheTelemetryLane) {
  observability::MetricRegistry registry{clock};
  observability::TagTelemetryEngine engine{tags, registry};
  ASSERT_TRUE(engine.activate("q1", "prod"));
  engine.emit_invalidation(*child_widget);
  engine.emit_event(*child_widget, 2);
  control::DevInspectorSources sources;
  sources.tags = &tags;
  sources.telemetry = &engine;
  control::DevInspectorModel scoped_model(application, *tree, sources);
  const auto snapshot = scoped_model.node_views("child");
  EXPECT_EQ(snapshot.telemetry_labels,
            (std::vector<std::string>{
                "q1 avui.telemetry.events=2",
                "q1 avui.telemetry.invalidations=1"}));
  EXPECT_EQ(snapshot.telemetry_labels_omitted, 0U);
  const nlohmann::json document = snapshot.to_json();
  EXPECT_EQ(document.at("telemetryLabels").size(), 2U);
  EXPECT_EQ(document.at("telemetryLabelsOmitted").get<std::uint64_t>(), 0U);
  engine.close();

  // The fixture model has no engine wired: the lane is truthfully empty.
  const auto plain = model->node_views("child");
  EXPECT_TRUE(plain.telemetry_labels.empty());
  EXPECT_EQ(plain.telemetry_labels_omitted, 0U);
}

TEST_F(InspectorFixture, TagsViewPaintsTelemetryLaneFirst) {
  observability::MetricRegistry registry{clock};
  observability::TagTelemetryEngine engine{tags, registry};
  ASSERT_TRUE(engine.activate("q1", "prod"));
  engine.emit_invalidation(*child_widget);
  control::DevInspectorSources sources;
  sources.tags = &tags;
  sources.telemetry = &engine;
  control::DevInspectorModel scoped_model(application, *tree, sources);
  ASSERT_TRUE(inspector->set_model(&scoped_model));
  ASSERT_TRUE(inspector->set_view("tags"));
  ASSERT_TRUE(inspector->refresh());
  Size size{80, 24};
  Rect frame{Point{0, 0}, size};
  inspector->measure(size);
  inspector->arrange(frame);
  Canvas canvas(size);
  Painter painter(canvas, frame);
  inspector->paint(painter);
  const std::string text = canvas_text(canvas, size);
  EXPECT_NE(text.find("telemetry labels=1 omitted=0"), std::string::npos);
  EXPECT_NE(text.find("q1 avui.telemetry.invalidations=1"), std::string::npos);
  EXPECT_NE(text.find("child: label,prod"), std::string::npos);
  engine.close();
}

TEST_F(InspectorFixture, WidgetPaintIsBoundedAndDeterministic) {
  EXPECT_TRUE(inspector->refresh());
  Size size{80, 24};
  Rect frame{Point{0, 0}, size};
  inspector->measure(size);
  inspector->arrange(frame);
  Canvas canvas(size);
  Painter painter(canvas, frame);
  inspector->paint(painter);
  const std::string first_text = canvas_text(canvas, size);
  Canvas canvas_two(size);
  Painter painter_two(canvas_two, frame);
  inspector->paint(painter_two);
  EXPECT_EQ(first_text, canvas_text(canvas_two, size));
  EXPECT_FALSE(first_text.empty());
}

} // namespace
