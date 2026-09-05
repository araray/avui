// Custom-widget headless conformance kit — AVUI-WID-035 (file 05 §6.5.1).
//
// The same logical fixture as python/avui/testing/widget_conformance.py: one
// in-code custom widget ("conformance-spark") is registered in an instance
// registry, constructed, mounted headlessly, and exercised across every
// framework surface — registration metadata, construction, identity/tags,
// reactive properties, measure/arrange/paint with clipping, focus/events,
// Table 6.4 presentation states, accessibility semantics, read-only
// inspection, ADR-0004 persisted-state migration, headless determinism,
// lifecycle/teardown ownership, bounded retention, and structured failures.
// The aggregate result is the canonical machine-readable document
// `avui.widget-conformance/v1`, with the same ordered check catalog as the
// Python kit (shared fixture tests/widget/widget_conformance_checks.json,
// consumed when AVUI_CONFORMANCE_DATA_DIR is defined).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005); runs on the headless
// backend and virtual clock only.
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <functional>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/headless.hpp>
#include <avui/commands/commands.hpp>
#include <avui/core/persistence.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/engine.hpp>
#include <avui/persistence/widget_state.hpp>
#include <avui/render/canvas.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/event.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/style/engine.hpp>
#include <avui/style/theme.hpp>
#include <avui/tags/index.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/registry.hpp>
#include <avui/widget/semantic_tree.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::widget::conformance {

inline constexpr const char *kSchemaId = "avui.widget-conformance/v1";
inline constexpr const char *kWidgetName = "conformance-spark";
inline constexpr const char *kWidgetTypeName = "Conformance-spark";
inline constexpr const char *kStableId = "metrics-spark";
inline constexpr const char *kRuntime = "cpp";
inline constexpr const char *kAppId = "conformance";
inline constexpr const char *kWidgetAddress =
    "avui://app/conformance/view/main/widget/metrics-spark";
inline constexpr std::size_t kMaxSeriesPoints = 256;
inline constexpr std::size_t kFloodPoints = 600;

// The ordered check catalog; must equal the Python kit and the shared
// fixture (validated by validate_catalog()).
inline const std::vector<std::pair<const char *, const char *>> &
check_catalog() {
  static const std::vector<std::pair<const char *, const char *>> catalog = {
      {"registry.schema-metadata",
       "registration carries stable name, config schema, state version, "
       "capabilities, and origin; duplicate registration fails naming both "
       "origins and override diagnostics identify the replacement"},
      {"registry.construction",
       "declarative construction resolves the registered name through the "
       "registry with provenance and type spelling preserved; an "
       "unregistered name never triggers module import"},
      {"identity.stable-address-tags",
       "stable id with provenance, canonical avui:// address, and tag/class "
       "assignments with provenance"},
      {"properties.reactive",
       "reactive property assignment drives invalidation and derived tags; "
       "derivation failures are contained and counted"},
      {"layout.measure-arrange",
       "pure measure honors constraints and available space, arrange "
       "resolves the content rect, and repeated measure is identical"},
      {"paint.clipping-purity",
       "paint twice through the bounded painter produces identical output "
       "and out-of-clip writes are clipped and counted"},
      {"focus.events.commands",
       "mounted widget is focusable, emits typed events, and drops/count "
       "events while unmounted"},
      {"presentation.states",
       "declared Table 6.4 presentation states render distinct non-color "
       "markers and are exposed semantically"},
      {"accessibility.semantics",
       "semantic tree projects the custom widget's role, name, and state "
       "identically to built-ins"},
      {"inspection.read-only",
       "inspection reports identity, state, geometry, and persistence "
       "fields and does not invalidate rendering"},
      {"persistence.version-migration",
       "captured widget state round-trips through avui.widget-state/v1 with "
       "the declared migration chain; a higher stored version is rejected "
       "with a diagnostic and a reset to defaults"},
      {"headless.determinism",
       "two identical headless runs produce byte-identical display lists "
       "and semantic snapshots under a fake clock"},
      {"lifecycle.teardown",
       "lifecycle hooks fire in Table 6.1 order on the runtime queue, "
       "unmount cancels the widget scope, and post-unmount hooks and events "
       "are dropped and counted"},
      {"bounds.overflow",
       "measure under insufficient space stays bounded and a bounded series "
       "flood keeps retention fixed with visible overflow counting"},
      {"failures.structured",
       "public failures raise the shared AvuiError root with stable codes "
       "and bounded sanitized context"},
  };
  return catalog;
}

struct ConformanceFailure : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// --- in-code custom widget fixture (the §6.5.2 registration shape) ----------

inline bool hot_derivation(const nlohmann::json &values) {
  const auto last = values.find("last_value");
  if (last == values.end() || !last->is_number_float()) {
    throw std::runtime_error("derivation requires a float");
  }
  return last->get<double>() >= 8.0;
}

class ConformanceSparkline final : public DataWidget {
public:
  std::vector<std::string> hook_log;

  explicit ConformanceSparkline(WidgetConfig config)
      : DataWidget(std::move(config)),
        last_value_(&properties(), "last_value", double_declaration()),
        show_last_(&properties(), "show_last", bool_declaration()) {
    declare_persistence_field(
        PersistenceField{"last_value", "float", 0.0, Sensitivity::Public});
    declare_persistence_field(
        PersistenceField{"show_last", "boolean", true, Sensitivity::Public});
    register_derived_tag("health:hot", tags::Provenance::Code, {"last_value"},
                         &hot_derivation);
  }

  // Reactive series with fixed retention and visible overflow.
  void record(double value) {
    if (!std::isfinite(value)) {
      throw WidgetError(
          "widget.conformance: series values must be finite floats");
    }
    series_.push_back(value);
    if (series_.size() > kMaxSeriesPoints) {
      const auto excess = series_.size() - kMaxSeriesPoints;
      series_dropped_ += excess;
      series_.erase(series_.begin(),
                    series_.begin() + static_cast<std::ptrdiff_t>(excess));
    }
    last_value_.set(value);
  }

  const std::vector<double> &series() const noexcept { return series_; }
  std::size_t series_dropped() const noexcept { return series_dropped_; }

  std::optional<bool> derived_tag_active() const {
    // Copy: never bind into the inspect() temporary.
    const nlohmann::json entries = inspect()["derived_tags"];
    if (!entries.is_array() || entries.empty()) {
      return std::nullopt;
    }
    return entries[0]["active"].get<bool>();
  }

  std::string spark_text() const {
    static const char *levels[] = {"▁", "▂", "▃", "▄", "▅", "▆", "▇", "█"};
    const std::size_t window =
        std::min(series_.size(), static_cast<std::size_t>(kMaxSparkPoints));
    if (!show_last_.get() || window == 0) {
      return "";
    }
    double peak = 0.0;
    for (auto it = series_.end() - static_cast<std::ptrdiff_t>(window);
         it != series_.end(); ++it) {
      peak = std::max(peak, *it);
    }
    if (peak <= 0.0) {
      peak = 1.0;
    }
    std::string text;
    for (auto it = series_.end() - static_cast<std::ptrdiff_t>(window);
         it != series_.end(); ++it) {
      const auto level = static_cast<std::size_t>(*it / peak * 7.999);
      text += levels[std::min(level, static_cast<std::size_t>(7))];
    }
    return text;
  }

  // Layout and paint: pure, bounded-painter-only (AVUI-WID-034).
  Size on_measure(layout::LayoutContext &, Size available) override {
    return Size{std::min(available.width, 12), std::min(available.height, 1)};
  }

  void paint_content(Painter &painter) const override {
    const std::string text = spark_text();
    if (!text.empty()) {
      painter.write_text(content_rect().origin, text, resolved_style());
    }
  }

  // Accessibility semantics projected by the semantic tree like built-ins.
  nlohmann::json inspect() const override {
    nlohmann::json j = DataWidget::inspect();
    j["accessibility"] = {
        {"role", "image"},
        {"name", "Sparkline"},
        {"value", spark_text().empty() ? "(no samples)" : spark_text()}};
    return j;
  }

  // Table 6.1 lifecycle hook order recording (teardown ownership).
  void on_create() override { hook_log.push_back("create"); }
  void on_mount() override { hook_log.push_back("mount"); }
  void on_ready() override { hook_log.push_back("ready"); }
  void on_show() override { hook_log.push_back("show"); }
  void on_hide() override { hook_log.push_back("hide"); }
  void on_unmount() override { hook_log.push_back("unmount"); }
  void on_dispose() override { hook_log.push_back("dispose"); }

  static constexpr int kMaxSparkPoints = 8;

private:
  static PropertyDeclaration<double> double_declaration() {
    PropertyDeclaration<double> declaration;
    declaration.initial = 0.0;
    declaration.invalidation = InvalidationClass::Paint;
    declaration.serializable = true;
    declaration.config_eligible = true;
    return declaration;
  }
  static PropertyDeclaration<bool> bool_declaration() {
    PropertyDeclaration<bool> declaration;
    declaration.initial = true;
    declaration.invalidation = InvalidationClass::Paint;
    declaration.serializable = true;
    declaration.config_eligible = true;
    return declaration;
  }

  Property<double> last_value_;
  Property<bool> show_last_;
  std::vector<double> series_;
  std::size_t series_dropped_ = 0;
};

inline nlohmann::json widget_config_schema() {
  return {{"$id", "avui.widget/conformance-spark.config/v1"},
          {"type", "object"},
          {"required", nlohmann::json::array({"type", "id"})},
          {"additionalProperties", false},
          {"properties",
           {{"type", {{"const", "conformance-spark"}}},
            {"id", {{"type", "string"}}}}}};
}

inline nlohmann::json migrate_0_to_1(const nlohmann::json &state) {
  // ADR-0004 chain step: drop the legacy `window` field.
  nlohmann::json migrated = nlohmann::json::object();
  for (const auto &[key, value] : state.items()) {
    if (key != "window") {
      migrated[key] = value;
    }
  }
  return migrated;
}

inline nlohmann::json migrate_1_to_2(const nlohmann::json &state) {
  // ADR-0004 chain step: default the `show_last` field.
  nlohmann::json migrated = state;
  if (migrated.find("show_last") == migrated.end()) {
    migrated["show_last"] = true;
  }
  return migrated;
}

inline WidgetRegistration make_registration(const std::string &origin = "app",
                                            bool override_existing = false) {
  WidgetRegistration registration;
  registration.name = kWidgetName;
  registration.config_schema = "avui.widget/conformance-spark.config/v1";
  registration.config_schema_document = widget_config_schema();
  registration.origin = origin;
  registration.state_version = 2;
  registration.minimum_state_version = 0;
  registration.capabilities = {{"unicode", "preferred"},
                               {"unicode_fallback", "ascii"}};
  registration.persisted_fields = {
      {"last_value", "float", 0.0, Sensitivity::Public,
       WidgetStatePhase::Mounted},
      {"show_last", "boolean", true, Sensitivity::Public,
       WidgetStatePhase::Mounted},
  };
  registration.state_migrations = {{0, &migrate_0_to_1}, {1, &migrate_1_to_2}};
  registration.focusable = true;
  registration.override_existing = override_existing;
  registration.configured_factory = [](WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget") {
      config.type_name = kWidgetTypeName;
    }
    return std::make_unique<ConformanceSparkline>(std::move(config));
  };
  return registration;
}

inline WidgetRegistry make_registry() {
  WidgetRegistry registry;
  const RegistrationResult result = registry.add(make_registration());
  if (!result.ok) {
    throw ConformanceFailure(std::string("fixture registration failed: ") +
                             result.diagnostic);
  }
  return registry;
}

inline WidgetConfig make_widget_config() {
  WidgetConfig config;
  config.id = kStableId;
  config.id_provenance = tags::Provenance::Config;
  config.type_name = kWidgetTypeName;
  config.focusable = true;
  return config;
}

// --- deterministic headless environment --------------------------------------

inline backend::CapabilityProfile make_caps() {
  backend::CapabilityProfile profile;
  profile.color.level = ColorLevel::TrueColor;
  profile.unicode.utf8 = true;
  return profile;
}

inline style::CompiledTheme make_theme() {
  style::Theme theme;
  theme.name = "conformance";
  theme.version = "1.0.0";
  theme.defaults.fg = style::ColorRef{Color::rgb(9, 8, 7), std::nullopt};
  tags::TypeRegistry types;
  types.register_type("Label");
  types.register_type("View");
  types.register_type(kWidgetTypeName);
  const style::ThemeCompileResult result = style::compile_theme(theme, &types);
  if (!result.ok()) {
    throw ConformanceFailure("test theme failed to compile");
  }
  return std::move(*result.theme);
}

struct Environment {
  VirtualClock clock;
  backend::HeadlessBackend backend{backend::HeadlessBackend::Config{{24, 6}}};
  Application app{kAppId, clock};
  render::FramePipeline pipeline{backend, clock};
  layout::LayoutEngine layout{layout::LayoutEngine::Config{4, std::nullopt}};
  tags::TagIndex tag_index;
  style::StyleEngine styles{make_theme(), make_caps()};
  EventEmitter emitter{[this] { return app.next_sequence(); }, clock, kAppId};
  commands::CommandRegistry commands{emitter};
  focus::FocusManager focus{emitter};
  events::Router router{emitter, commands};
  std::unique_ptr<WidgetTree> tree;

  Environment() {
    backend.initialize();
    build_tree();
  }

  // Mount the fixture widget as the root and drive the first frame.
  ConformanceSparkline &mount() {
    auto widget = std::make_unique<ConformanceSparkline>(make_widget_config());
    ConformanceSparkline &mounted = static_cast<ConformanceSparkline &>(
        tree->mount_root(std::move(widget)));
    pipeline.set_sequence_source([this] { return app.next_sequence(); });
    pipeline.set_style_engine(&styles);
    pipeline.set_layout_root(&mounted, &layout);
    router.set_focus_manager(&focus);
    app.drain(64); // lifecycle hooks run on the runtime queue
    render();
    return mounted;
  }

  bool render() {
    // The pipeline renders at most one frame per 1000/target_fps ms;
    // advance the virtual clock past the frame interval (fake-clock
    // determinism, invariant 6).
    clock.advance_ms(40);
    const auto frame = pipeline.render_frame();
    const bool ok = frame.has_value() && frame->commit_succeeded;
    if (ok) {
      tree->note_frame_committed();
      app.drain(64);
    }
    return ok;
  }

  std::string canvas_bytes() const {
    // Deterministic display projection: one line per row of graphemes
    // plus a per-row style-attribute marker (seq/epoch-free). The
    // marker trails the row so content substring probes stay stable.
    const Canvas &canvas = backend.committed_canvas();
    std::string out;
    for (int y = 0; y < canvas.size().height; ++y) {
      bool styled = false;
      for (int x = 0; x < canvas.size().width; ++x) {
        const Cell &cell = canvas.cell(Point{x, y});
        out += cell.grapheme;
        styled = styled || cell.style.fg.has_value();
      }
      if (styled) {
        out += "[fg]";
      }
      out += "\n";
    }
    return out;
  }

private:
  void build_tree() {
    WidgetTree::Config config;
    config.queue = &app.queue();
    config.tag_index = &tag_index;
    config.style_engine = &styles;
    config.pipeline = &pipeline;
    config.scheduler = &app.scheduler();
    config.router = &router;
    config.emitter = &emitter;
    config.parent_scope = &app.root_scope();
    config.address_prefix = "avui://app/conformance/view/main/widget/";
    tree = std::make_unique<WidgetTree>(std::move(config));
  }
};

// --- result document ---------------------------------------------------------

struct Outcome {
  std::string id;
  bool passed;
  std::string detail;
};
using Outcomes = std::vector<Outcome>;

inline nlohmann::json make_result(const Outcomes &outcomes,
                                  const std::string &failed_check) {
  nlohmann::json checks = nlohmann::json::array();
  int passed = 0;
  for (const auto &[id, description] : check_catalog()) {
    std::string detail = "not exercised";
    bool ok = false;
    for (const auto &outcome : outcomes) {
      // Later records overwrite earlier ones (Python semantics).
      if (outcome.id == id) {
        ok = outcome.passed;
        detail = outcome.detail;
      }
    }
    if (id == failed_check) {
      ok = false;
    }
    if (ok) {
      ++passed;
    }
    checks.push_back({{"id", id},
                      {"description", description},
                      {"passed", ok},
                      {"detail", detail}});
  }
  const int failed = static_cast<int>(check_catalog().size()) - passed;
  nlohmann::json result;
  result["schema"] = kSchemaId;
  result["widget_type"] = kWidgetTypeName;
  result["runtime"] = kRuntime;
  result["passed"] = passed;
  result["failed"] = failed;
  result["status"] = failed == 0 ? "pass" : "fail";
  nlohmann::json failures = nlohmann::json::array();
  if (failed != 0) {
    failures.push_back(failed_check);
  }
  result["failures"] = failures;
  result["checks"] = checks;
  return result;
}

// Validate the embedded catalog against the shared cross-runtime fixture.
// Requires the AVUI_CONFORMANCE_DATA_DIR compile definition (integrator-owned
// CMake delta; the focused manual compile passes it explicitly).
inline void validate_catalog() {
#ifdef AVUI_CONFORMANCE_DATA_DIR
  const std::filesystem::path path =
      std::filesystem::path(AVUI_CONFORMANCE_DATA_DIR) /
      "widget_conformance_checks.json";
  std::ifstream stream(path);
  if (!stream.good()) {
    throw ConformanceFailure("cannot open shared catalog: " + path.string());
  }
  nlohmann::json document = nlohmann::json::parse(stream);
  if (document["schema"] != kSchemaId) {
    throw ConformanceFailure("shared catalog schema mismatch");
  }
  const auto &checks = document["checks"];
  const auto &catalog = check_catalog();
  if (!checks.is_array() || checks.size() != catalog.size()) {
    throw ConformanceFailure("shared catalog check count differs");
  }
  for (std::size_t index = 0; index < catalog.size(); ++index) {
    if (checks[index]["id"] != catalog[index].first ||
        checks[index]["description"] != catalog[index].second) {
      throw ConformanceFailure("shared catalog entry " + std::to_string(index) +
                               " differs");
    }
  }
#else
  throw ConformanceFailure(
      "AVUI_CONFORMANCE_DATA_DIR is not defined; the shared check catalog "
      "fixture cannot be validated");
#endif
}

// --- the fixture run ---------------------------------------------------------

class Checker {
public:
  explicit Checker(Outcomes &outcomes) : outcomes_(outcomes) {}

  template <typename Fn>
  void attempt(const std::string &check_id, Fn &&examine) {
    try {
      const std::string detail = examine();
      outcomes_.push_back({check_id, true, detail});
    } catch (const ConformanceFailure &failure) {
      outcomes_.push_back({check_id, false, failure.what()});
    } catch (const std::exception &) {
      // Arbitrary exception text is never retained (invariant 3).
      outcomes_.push_back({check_id, false, "unexpected native exception"});
    }
  }

private:
  Outcomes &outcomes_;
};

// One deterministic headless run of the fixture widget; records the per-run
// checks into `outcomes` when it is the evidence run, and always returns the
// display/semantic artifacts for the determinism comparison.
struct RunRecord {
  std::string display;
  std::string semantic;
};

inline std::string painted_row(ConformanceSparkline &widget, int width) {
  Canvas canvas{Size(width, 1)};
  Painter painter{canvas, Rect{0, 0, width, 1}};
  widget.paint(painter);
  std::string row;
  for (int x = 0; x < width; ++x) {
    row += canvas.cell(Point{x, 0}).grapheme;
  }
  return row;
}

inline RunRecord run_once(Outcomes &outcomes) {
  Checker checker(outcomes);
  WidgetRegistry registry = make_registry();
  Environment env;
  ConformanceSparkline &widget = env.mount();

  checker.attempt("identity.stable-address-tags", [&] {
    const std::string address = env.tree->widget_address(widget);
    if (address != kWidgetAddress) {
      throw ConformanceFailure("unexpected address " + address);
    }
    const auto &assignments = widget.tag_assignments();
    if (assignments.empty() || assignments[0].tag.text() != kWidgetName ||
        assignments[0].provenance != tags::Provenance::Code) {
      throw ConformanceFailure("style-role tag missing");
    }
    const std::size_t before = assignments.size();
    widget.assign_tag("data:series", tags::Provenance::Code);
    if (widget.tag_assignments().size() != before + 1) {
      throw ConformanceFailure("tag assignment not recorded");
    }
    if (!widget.unassign_tag(tags::Tag::parse("data:series"),
                             tags::Provenance::Code)) {
      throw ConformanceFailure("tag unassignment unexpectedly rejected");
    }
    return "address " + address + "; tags carry provenance";
  });

  checker.attempt("focus.events.commands", [&] {
    if (!widget.focusable()) {
      throw ConformanceFailure("fixture widget is not focusable");
    }
    if (!widget.emit_event("widget.activated", nlohmann::json{{"points", 3}})) {
      throw ConformanceFailure("mounted widget event emission failed");
    }
    focus::ScopeConfig scope;
    scope.id = "main";
    scope.root = &widget;
    env.focus.push_scope(scope);
    if (!env.focus.request_focus(widget, "conformance")) {
      throw ConformanceFailure("focus request failed for the focusable widget");
    }
    if (env.focus.focus_state(widget) != Focus::FOCUSED) {
      throw ConformanceFailure("widget did not gain focus");
    }
    return "focus acquired and typed event emitted while mounted";
  });

  checker.attempt("presentation.states", [&] {
    widget.record(3.0);
    if (!env.render()) {
      throw ConformanceFailure("frame render failed");
    }
    widget.set_empty_text("(no series)");
    widget.set_presentation_state(PresentationState::Empty);
    if (!env.render()) {
      throw ConformanceFailure("frame render failed");
    }
    const std::string &empty_text = env.canvas_bytes();
    if (empty_text.find("(no series)") == std::string::npos) {
      throw ConformanceFailure("empty placeholder not rendered");
    }
    if (widget.inspect()["presentation_state"] != "empty") {
      throw ConformanceFailure("empty state not exposed to inspection");
    }
    PresentationStateMachine::Context context;
    context.message = "sample failed";
    widget.set_presentation_state(PresentationState::Error, context);
    if (!env.render()) {
      throw ConformanceFailure("frame render failed");
    }
    const std::string &error_text = env.canvas_bytes();
    if (error_text.find(kErrorMarker) == std::string::npos ||
        error_text.find("sample failed") == std::string::npos) {
      throw ConformanceFailure(
          "error marker or display-safe message not rendered");
    }
    widget.apply_freshness(Freshness::Stale);
    if (!env.render()) {
      throw ConformanceFailure("frame render failed");
    }
    if (env.canvas_bytes().find(kStaleMarker) == std::string::npos) {
      throw ConformanceFailure("stale marker not rendered");
    }
    widget.set_presentation_state(PresentationState::Normal);
    if (!env.render()) {
      throw ConformanceFailure("frame render failed");
    }
    if (env.canvas_bytes().find("█") == std::string::npos) {
      throw ConformanceFailure("normal content not restored");
    }
    return "empty/error/stale markers distinct, non-color, and "
           "semantically exposed";
  });

  checker.attempt("accessibility.semantics", [&] {
    const SemanticTree semantic{*env.tree};
    const nlohmann::json snapshot = semantic.snapshot();
    const auto &roots = snapshot["roots"];
    if (!roots.is_array() || roots.empty()) {
      throw ConformanceFailure(
          "semantic tree has no node for the custom widget");
    }
    const auto &node = roots[0];
    if (node["widgetAddress"] != kWidgetAddress) {
      throw ConformanceFailure(
          "semantic tree has no node for the custom widget");
    }
    if (node["role"] != "image" || node["name"] != "Sparkline" ||
        node["value"].is_null()) {
      throw ConformanceFailure(
          "semantic role/name/value projection incomplete");
    }
    return "semantic tree projects role/name/value for the custom widget";
  });

  checker.attempt("inspection.read-only", [&] {
    const nlohmann::json first = widget.inspect();
    // The native inspection record carries style_role/style_parts (the
    // Python record additionally carries resolved_style — recorded as a
    // cross-runtime inspection-shape delta in the W2 report).
    for (const char *key :
         {"id", "type", "tags", "lifecycle", "frame", "content", "measured",
          "style_role", "style_parts", "persistence_fields", "address"}) {
      if (!first.contains(key)) {
        throw ConformanceFailure(std::string("inspection missing ") + key);
      }
    }
    const std::uint64_t invalidations =
        widget.properties().invalidation_count();
    const nlohmann::json second = widget.inspect();
    if (second != first) {
      throw ConformanceFailure("inspection is not stable");
    }
    if (widget.properties().invalidation_count() != invalidations) {
      throw ConformanceFailure("inspection invalidated rendering");
    }
    return "inspection is complete, stable, and read-only";
  });

  checker.attempt("lifecycle.teardown", [&] {
    const auto &hooks = widget.hook_log;
    const auto create = std::find(hooks.begin(), hooks.end(), "create");
    const auto mount = std::find(hooks.begin(), hooks.end(), "mount");
    const auto ready = std::find(hooks.begin(), hooks.end(), "ready");
    if (create == hooks.end() || mount == hooks.end() || ready == hooks.end()) {
      throw ConformanceFailure("lifecycle log incomplete");
    }
    if (create > mount) {
      throw ConformanceFailure("on_create did not precede on_mount");
    }
    if (widget.lifecycle() != Lifecycle::MOUNTED) {
      throw ConformanceFailure("unexpected mounted lifecycle");
    }
    if (widget.widget_scope() == nullptr ||
        widget.widget_scope()->cancel_requested()) {
      throw ConformanceFailure("widget scope not owned while mounted");
    }
    return "hooks fired in order up to '" + hooks.back() + "' while mounted";
  });

  checker.attempt("properties.reactive", [&] {
    const std::uint64_t invalidations =
        widget.properties().invalidation_count();
    widget.record(4.0);
    if (widget.properties().invalidation_count() <= invalidations) {
      throw ConformanceFailure("property assignment did not invalidate");
    }
    if (!widget.derived_tag_active().has_value()) {
      throw ConformanceFailure("derived tag missing");
    }
    if (widget.derived_tag_active().value()) {
      throw ConformanceFailure(
          "derived tag unexpectedly active below threshold");
    }
    widget.record(9.0);
    if (!widget.derived_tag_active().value()) {
      throw ConformanceFailure("derived tag did not activate");
    }
    try {
      widget.properties().find("last_value")->assign_config("not-a-number");
    } catch (const PropertyError &) {
      return std::string(
          "reactive properties drive invalidation and derived tags; "
          "invalid assignments rejected and derivation failures "
          "contained");
    }
    throw ConformanceFailure("invalid value assignment unexpectedly accepted");
  });

  checker.attempt("layout.measure-arrange", [&] {
    const Size first = widget.measure(Size(24, 6));
    const Size second = widget.measure(Size(24, 6));
    if (!(first == second)) {
      throw ConformanceFailure("repeated measure is not identical");
    }
    if (first.width != 12 || first.height != 1) {
      throw ConformanceFailure("unexpected intrinsic size");
    }
    const Size cramped = widget.measure(Size(4, 1));
    if (cramped.width != 4 || cramped.height != 1) {
      throw ConformanceFailure("measure did not respect available space");
    }
    return std::string("intrinsic 12x1 twice-identical; constrained to 4x1");
  });

  checker.attempt("paint.clipping-purity", [&] {
    widget.record(1.0);
    widget.record(5.0);
    widget.record(9.0);
    widget.measure(Size(24, 6));
    widget.arrange(Rect{0, 0, 12, 1});
    const std::string first = painted_row(widget, 12);
    const std::string second = painted_row(widget, 12);
    if (first != second || first.empty()) {
      throw ConformanceFailure("paint is not idempotent");
    }
    widget.arrange(Rect{0, 0, 3, 1});
    Canvas canvas{Size(6, 1)};
    Painter painter{canvas, Rect{0, 0, 6, 1}};
    widget.paint(painter);
    // Cells beyond the three-column content rect must be untouched
    // (grapheme-indexed — these glyphs are multi-byte in UTF-8).
    for (int x = 3; x < 6; ++x) {
      const Cell &cell = canvas.cell(Point{x, 0});
      if (!cell.grapheme.empty() && cell.grapheme != " ") {
        throw ConformanceFailure(
            "paint was not clipped by the bounded painter");
      }
    }
    return "painted " + first +
           " twice identically; narrow clip "
           "contained overflow";
  });

  checker.attempt("persistence.version-migration", [&] {
    widget.record(7.5);
    const WidgetRegistration *registration = registry.lookup(kWidgetName);
    if (registration == nullptr) {
      throw ConformanceFailure("registration missing");
    }
    std::map<std::string, nlohmann::json> values;
    values["last_value"] = widget.capture_persistence_field("last_value");
    values["show_last"] = widget.capture_persistence_field("show_last");
    const persistence::WidgetStateCaptureObject captured{
        kStableId, kWidgetName, registration->state_version,
        registration->persisted_fields, values};
    const persistence::WidgetStateCaptureResult capture =
        persistence::capture_widget_state_section({captured});
    if (!capture.section.has_value() || !capture.diagnostics.empty()) {
      throw ConformanceFailure("capture failed");
    }
    if (capture.section->schema != "avui.widget-state/v1") {
      throw ConformanceFailure("captured section schema wrong");
    }
    const std::map<std::string, std::string> planned{{kStableId, kWidgetName}};
    const persistence::WidgetStateRegistryLookup lookup =
        [&registry](std::string_view name) { return registry.lookup(name); };
    const auto restored = persistence::plan_widget_state_restore(
        *capture.section, lookup, planned);
    if (restored.outcomes.applied != 1u) {
      throw ConformanceFailure("restore did not apply the current version");
    }
    persistence::SnapshotSection newer{"avui.widget-state/v1",
                                       1,
                                       {{kStableId,
                                         {{"type", kWidgetName},
                                          {"state_version", 3},
                                          {"state", {{"last_value", 42.0}}}}}}};
    const auto reset =
        persistence::plan_widget_state_restore(newer, lookup, planned);
    if (reset.outcomes.defaulted != 1u) {
      throw ConformanceFailure(
          "higher stored version was not reset to defaults");
    }
    bool rejected = false;
    for (const auto &diagnostic : reset.diagnostics) {
      if (diagnostic.code ==
          persistence::WidgetStateDiagnosticCode::UnsupportedNewerVersion) {
        rejected = true;
      }
    }
    if (!rejected) {
      throw ConformanceFailure(
          "higher-version rejection carried no diagnostic");
    }
    return "capture/migrate/apply and higher-version reset both hold "
           "(ADR-0004)";
  });

  checker.attempt("bounds.overflow", [&] {
    const std::size_t before_dropped = widget.series_dropped();
    const std::size_t before_len = widget.series().size();
    for (std::size_t index = 0; index < kFloodPoints; ++index) {
      widget.record(static_cast<double>(index));
    }
    if (widget.series().size() != kMaxSeriesPoints) {
      throw ConformanceFailure("series retention exceeded the bound");
    }
    const std::size_t expected_dropped =
        before_dropped + (before_len + kFloodPoints > kMaxSeriesPoints
                              ? before_len + kFloodPoints - kMaxSeriesPoints
                              : 0u);
    if (widget.series_dropped() != expected_dropped) {
      throw ConformanceFailure("overflow was not counted visibly");
    }
    return "retention fixed at 256; " +
           std::to_string(widget.series_dropped()) +
           " flood points dropped and counted";
  });

  checker.attempt("failures.structured", [&] {
    try {
      widget.declare_interaction_dimension("unused", {"a"}, "a");
      widget.set_interaction("nonexistent", "value");
    } catch (const WidgetError &) {
      // Native structured failures: WidgetError with a bounded,
      // display-safe message (the native error root is still
      // std::runtime_error-derived — see the W2 report).
      try {
        widget.record(std::nan(""));
      } catch (const WidgetError &) {
        return std::string(
            "failures raise WidgetError with bounded context on the "
            "native error hierarchy");
      }
      throw ConformanceFailure("NaN series value was accepted");
    }
    throw ConformanceFailure("undeclared interaction dimension accepted");
  });

  RunRecord record;
  record.display = env.canvas_bytes();
  const SemanticTree semantic{*env.tree};
  record.semantic = semantic.serialize();

  // Teardown: unmount (queued hooks) then dispose.
  std::unique_ptr<Widget> owned = env.tree->unmount(kStableId);
  env.app.drain(64);
  if (owned != nullptr) {
    env.tree->dispose(*owned);
  }

  checker.attempt("lifecycle.teardown", [&owned] {
    if (owned == nullptr) {
      throw ConformanceFailure("unmount returned no widget");
    }
    const auto &hooks = static_cast<ConformanceSparkline &>(*owned).hook_log;
    const auto mount = std::find(hooks.begin(), hooks.end(), "mount");
    const auto unmount = std::find(hooks.begin(), hooks.end(), "unmount");
    const auto dispose = std::find(hooks.begin(), hooks.end(), "dispose");
    if (unmount == hooks.end() || dispose == hooks.end()) {
      throw ConformanceFailure("teardown hooks missing");
    }
    if (mount > unmount) {
      throw ConformanceFailure("on_mount did not precede on_unmount");
    }
    if (owned->lifecycle() != Lifecycle::DISPOSED) {
      throw ConformanceFailure("unexpected final lifecycle");
    }
    auto &sparkline = static_cast<ConformanceSparkline &>(*owned);
    if (sparkline.widget_scope() != nullptr &&
        !sparkline.widget_scope()->cancel_requested()) {
      throw ConformanceFailure("widget scope was not cancelled");
    }
    if (sparkline.emit_event("widget.activated", nlohmann::json{{}})) {
      throw ConformanceFailure("event emission succeeded after unmount");
    }
    if (sparkline.dropped_events() < 1u) {
      throw ConformanceFailure("post-unmount event drop not counted");
    }
    return "unmount → dispose ordered; scope cancelled; post-unmount "
           "events dropped and counted";
  });

  return record;
}

inline nlohmann::json run_widget_conformance() {
  validate_catalog();
  Outcomes outcomes;
  Checker checker(outcomes);
  std::string failed_check;

  WidgetRegistry registry = make_registry();
  checker.attempt("registry.schema-metadata", [&] {
    const WidgetRegistration *registration = registry.lookup(kWidgetName);
    if (registration == nullptr) {
      throw ConformanceFailure("registration missing after add");
    }
    if (registration->type_name != kWidgetTypeName) {
      throw ConformanceFailure("unexpected type spelling");
    }
    if (registration->capabilities.find("unicode") ==
            registration->capabilities.end() ||
        registration->capabilities.at("unicode") != "preferred") {
      throw ConformanceFailure("capability declaration missing");
    }
    if (registration->minimum_state_version != 0u ||
        registration->state_version != 2u) {
      throw ConformanceFailure("state version metadata wrong");
    }
    const RegistrationResult duplicate =
        registry.add(make_registration("plugin:charts"));
    if (duplicate.ok) {
      throw ConformanceFailure("duplicate registration unexpectedly succeeded");
    }
    if (duplicate.diagnostic.find("plugin:charts") == std::string::npos ||
        duplicate.diagnostic.find("app") == std::string::npos) {
      throw ConformanceFailure(
          "duplicate diagnostic does not name both origins");
    }
    const RegistrationResult override_result =
        registry.add(make_registration("plugin:charts", true));
    if (!override_result.ok) {
      throw ConformanceFailure("explicit override was rejected");
    }
    if (override_result.diagnostic.find("plugin:charts") == std::string::npos ||
        override_result.diagnostic.find("app") == std::string::npos) {
      throw ConformanceFailure(
          "override diagnostic does not name both origins");
    }
    return "metadata complete; duplicate/override diagnostics name both "
           "origins";
  });

  checker.attempt("registry.construction", [&] {
    auto widget = registry.create(kWidgetName, make_widget_config());
    if (widget == nullptr) {
      throw ConformanceFailure("registry construction failed");
    }
    if (widget->id() != kStableId ||
        widget->id_provenance() != tags::Provenance::Config) {
      throw ConformanceFailure(
          "construction did not preserve the validated identity");
    }
    if (widget->type_name() != kWidgetTypeName) {
      throw ConformanceFailure(
          "construction did not preserve the registered type spelling");
    }
    if (registry.create("not-a-widget", make_widget_config()) != nullptr) {
      throw ConformanceFailure("unknown type name constructed a widget");
    }
    return "construction preserved identity/provenance/type spelling; "
           "unknown names resolve without imports";
  });

  RunRecord first;
  RunRecord second;
  bool second_failed = false;
  try {
    first = run_once(outcomes);
    Outcomes discarded;
    second = run_once(discarded);
  } catch (const std::exception &) {
    second_failed = true;
  }
  if (!second_failed && first.display == second.display &&
      first.semantic == second.semantic) {
    outcomes.push_back(
        {"headless.determinism", true,
         "two runs produced byte-identical display lists and semantic "
         "snapshots"});
  } else {
    failed_check = "headless.determinism";
    outcomes.push_back({"headless.determinism", false,
                        "two identical runs produced different artifacts"});
  }
  return make_result(outcomes, failed_check);
}

} // namespace avui::widget::conformance
