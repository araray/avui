// Custom widget/plugin — B07-R2 reference application, C++ realization
// (Table 16.14 row 7). Mirrors custom_widget_plugin.py.
//
// Scenario families (Table 16.6, cited by Table 16.14): AC-RENDER (the
// custom widget's paint/layout contract, deterministic headless frames) and
// AC-PERSIST (registration-declared persisted state with adjacent version
// migrations, per ADR-0004).
//
// Walkthrough on public APIs only: widget contract (typed properties,
// measured layout, grapheme-safe painting, non-color state markers),
// registry metadata (config JSON Schema, state_version 2, declared
// persisted fields, adjacent 0→1→2 migration chain), DI scopes
// (application + widget child, reverse-order disposal, AVUI-PLG-019/020),
// headless contract (WidgetTree under a virtual clock; inert planning never
// executes the factory, ADR-0004 §8), and the persistence round trip
// (capture → avui.snapshot/v1 → encode/decode → plan restore; v1 migrates,
// v3 is rejected with defaults plus a named diagnostic, capture round-trip
// identity).
//
// Execution posture (ADR-0006): in-process trusted code only; no
// out-of-process plugin isolation boundary exists in this build.
//
// Build against the installed AVUI C++ package (see CMakeLists.txt):
//   cmake -S examples/reference/custom_widget_plugin \
//         -B build-custom-widget -DCMAKE_PREFIX_PATH=<prefix>
//   cmake --build build-custom-widget
//   ./build-custom-widget/custom_widget_plugin

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/config/composition.hpp>
#include <avui/config/source.hpp>
#include <avui/config/validation.hpp>
#include <avui/core/error.hpp>
#include <avui/core/persistence.hpp>
#include <avui/layout/fallback.hpp>
#include <avui/plugins/container.hpp>
#include <avui/persistence/restore.hpp>
#include <avui/persistence/snapshot.hpp>
#include <avui/persistence/widget_state.hpp>
#include <avui/render/canvas.hpp>
#include <avui/runtime/application.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/property.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/builtins.hpp>

namespace {

constexpr const char* kWidgetName = "example-thermometer";
constexpr const char* kStableId = "boiler-thermometer";
const avui::Size kViewport{48, 8};
constexpr std::int64_t kFreshnessMs = 5'000;
constexpr double kReadingMin = -50.0;
constexpr double kReadingMax = 150.0;

int g_factory_calls = 0;

// Migration 0→1: drop the pre-envelope legacy `window` member.
nlohmann::json drop_legacy_window(const nlohmann::json& state) {
    nlohmann::json migrated = nlohmann::json::object();
    for (auto member = state.begin(); member != state.end(); ++member) {
        if (member.key() != "window") {
            migrated[member.key()] = member.value();
        }
    }
    return migrated;
}

// Migration 1→2: introduce the unit `scale` with its default.
nlohmann::json add_scale(const nlohmann::json& state) {
    nlohmann::json migrated = state;
    if (!migrated.contains("scale")) {
        migrated["scale"] = "celsius";
    }
    return migrated;
}

class CalibrationService {
  public:
    CalibrationService() : CalibrationService(0.0) {}
    explicit CalibrationService(double offset) : offset_(offset) {}
    double offset_;
};

// The custom widget: a vertical thermometer gauge with explicit, non-color
// state presentation (empty/loading/fresh/stale/error/degraded).
class Thermometer final : public avui::Widget {
  public:
    explicit Thermometer(avui::WidgetConfig config)
        : avui::Widget([&config] {
              avui::WidgetConfig value = config;
              value.type_name = "Example-thermometer";
              value.style_role = "gauge";
              return value;
          }()) {
    }

    avui::Property<double>& reading_property() { return reading_; }
    avui::Property<std::string>& scale_property() { return scale_; }

    void set_scale(std::string value) { scale_.set(std::move(value)); }

    void set_clock_now(std::function<std::int64_t()> provider) {
        now_ms_ = std::move(provider);
    }

    bool publish_sample(double reading, std::int64_t now_ms,
                        bool degraded = false) {
        if (reading < kReadingMin || reading > kReadingMax) {
            // Typed domain: out-of-range readings are refused, not clamped.
            return false;
        }
        reading_.set(std::round(reading * 10.0) / 10.0);
        has_sample_ = true;
        sample_at_ms_ = now_ms;
        degraded_ = degraded;
        return true;
    }

    double reading() const { return reading_.get(); }
    const std::string& scale() const { return scale_.get(); }

    std::pair<std::string, std::string> state_flags(
        std::int64_t now_ms) const {
        if (degraded_) {
            return {"degraded", "!"};
        }
        if (!has_sample_) {
            return {"empty", "-"};
        }
        const std::int64_t age = now_ms - sample_at_ms_;
        if (age > kFreshnessMs) {
            return {"stale", "\u2205"};
        }
        if (reading_.get() < 0.0) {
            return {"error", "!"};
        }
        return {"fresh", " "};
    }

    avui::Size on_measure(avui::layout::LayoutContext&,
                          avui::Size available) override {
        return avui::Size{std::min<std::int32_t>(48, available.width),
                          std::min<std::int32_t>(6, available.height)};
    }

    void on_paint(avui::Painter& painter) const override {
        const avui::Rect content = content_rect();
        if (content.size.width <= 0 || content.size.height <= 0) {
            return;
        }
        const avui::Style style = resolved_style();
        const std::int64_t now =
            now_ms_ ? now_ms_() : (has_sample_ ? sample_at_ms_ : 0);
        const auto [state, marker] = state_flags(now);
        std::string line;
        if (!has_sample_) {
            line = marker + " boiler -- no sample yet [" + state + "]";
        } else {
            char value[16];
            std::snprintf(value, sizeof(value), "%6.1f", reading_.get());
            line = marker + " boiler " + value + " deg " + scale_.get() +
                   " [" + state + "]";
        }
        painter.write_text(avui::Point{content.origin.x, content.origin.y},
                           line, style);
        // The gauge column: filled proportionally to the reading domain.
        const std::int32_t column_x = content.origin.x + 2;
        const std::int32_t top = content.origin.y + 2;
        const std::int32_t height = std::max<std::int32_t>(
            1, content.size.height - 2);
        const double fraction =
            (reading_.get() - kReadingMin) / (kReadingMax - kReadingMin);
        const double clamped = std::min(std::max(fraction, 0.0), 1.0);
        const std::int32_t filled =
            static_cast<std::int32_t>(std::lround(height * clamped));
        for (std::int32_t row = 0; row < height; ++row) {
            painter.write_text(avui::Point{column_x, top + row},
                               row >= height - filled ? "#" : ".", style);
        }
    }

  private:
    avui::Property<double> reading_{
        &properties(), "reading", [] {
            avui::PropertyDeclaration<double> declaration;
            declaration.initial = 0.0;
            declaration.invalidation = avui::InvalidationClass::Paint;
            return declaration;
        }()};
    avui::Property<std::string> scale_{
        &properties(), "scale", [] {
            avui::PropertyDeclaration<std::string> declaration;
            declaration.initial = "celsius";
            declaration.invalidation = avui::InvalidationClass::Paint;
            return declaration;
        }()};
    bool has_sample_ = false;
    std::int64_t sample_at_ms_ = 0;
    bool degraded_ = false;
    std::function<std::int64_t()> now_ms_;
};

avui::WidgetRegistration thermometer_registration() {
    avui::WidgetRegistration registration;
    registration.name = kWidgetName;
    registration.type_name = "Example-thermometer";
    registration.config_schema = "avui.widget/example-thermometer.config/v1";
    registration.config_schema_document = nlohmann::json{
        {"$id", "avui.widget/example-thermometer.config/v1"},
        {"type", "object"},
        {"required", nlohmann::json::array({"type", "id"})},
        {"additionalProperties", false},
        {"properties",
         nlohmann::json{
             {"type", nlohmann::json{{"const", kWidgetName}}},
             {"id",
              nlohmann::json{{"type", "string"},
                             {"minLength", 1},
                             {"maxLength", 128}}}}}};
    registration.state_version = 2;
    registration.minimum_state_version = 0;
    registration.origin = "app";
    registration.persisted_fields = {
        {"reading", "float", 0.0, avui::Sensitivity::Public,
         avui::WidgetStatePhase::Mounted},
        {"scale", "string", "celsius", avui::Sensitivity::Public,
         avui::WidgetStatePhase::Builder},
    };
    registration.state_migrations = {
        {0, drop_legacy_window},
        {1, add_scale},
    };
    registration.configured_factory = [](avui::WidgetConfig config) {
        ++g_factory_calls;
        return std::make_unique<Thermometer>(std::move(config));
    };
    return registration;
}

avui::WidgetRegistry full_registry(bool* ok) {
    avui::WidgetRegistry registry;
    *ok &= avui::widgets::register_builtin_widgets(registry).ok;
    const auto result = registry.add(thermometer_registration());
    *ok &= result.ok;
    return registry;
}

std::vector<std::string> render_rows(avui::WidgetTree& tree,
                                     avui::Size viewport) {
    if (viewport.width < avui::layout::kDefaultMinSize.width ||
        viewport.height < avui::layout::kDefaultMinSize.height) {
        const std::string message(avui::layout::kTooSmallMessage);
        const auto padding =
            (viewport.width - static_cast<std::int32_t>(message.size())) / 2;
        return {std::string(padding > 0 ? padding : 0, ' ') + message};
    }
    avui::layout::LayoutContext context;
    for (const auto& root : tree.roots()) {
        root->measure(context, viewport);
        root->arrange(context,
                      avui::Rect{avui::Point{0, 0}, viewport});
    }
    avui::Canvas canvas(viewport);
    avui::Painter painter(canvas, avui::Rect{avui::Point{0, 0}, viewport});
    for (const auto& root : tree.roots()) {
        root->paint(painter);
    }
    std::vector<std::string> rows;
    for (std::int32_t y = 0; y < viewport.height; ++y) {
        std::string row;
        for (std::int32_t x = 0; x < viewport.width; ++x) {
            row += canvas.cell(avui::Point{x, y}).grapheme;
        }
        const std::size_t last = row.find_last_not_of(' ');
        if (last == std::string::npos) {
            continue;
        }
        rows.push_back(row.substr(0, last + 1));
    }
    return rows;
}

nlohmann::json run_headless_scenario() {
    nlohmann::json verdict = nlohmann::json::object();
    bool ok = true;
    avui::WidgetRegistry registry = full_registry(&ok);
    verdict["registration_ok"] = ok;
    if (!ok) {
        return verdict;
    }

    // Inert pass (ADR-0004 §8): a construction plan over the registration
    // metadata never executes the factory.
    const std::string source =
        "schema: avui.app/v1\n"
        "application: {name: Custom Widget Plugin, id: dev.example.thermometer,"
        " profile: core}\n"
        "views: {main: {children: [{type: " +
        std::string(kWidgetName) + ", id: " + std::string(kStableId) + "}]}}\n";
    auto parsed = avui::config::parse_app_source(source,
                                                 "custom-widget-plugin.yaml");
    const int inert_before = g_factory_calls;
    avui::config::ConstructionPlanOptions options;
    options.catalog = avui::config::declarative_catalog(registry);
    auto planned = avui::config::build_app_construction_plan(
        std::move(*parsed.document), std::move(options));
    verdict["inert_plan_ok"] = planned.ok();
    verdict["factory_calls_during_planning"] =
        g_factory_calls - inert_before;

    // Live construction through the registered factory.
    avui::WidgetConfig widget_config;
    widget_config.id = kStableId;
    auto built_owner = registry.create(kWidgetName, widget_config);
    auto* built = dynamic_cast<Thermometer*>(built_owner.get());
    verdict["factory_is_widget"] = built != nullptr;
    verdict["factory_calls_total"] = g_factory_calls;
    if (built == nullptr) {
        return verdict;
    }

    avui::VirtualClock clock;
    avui::Application application("custom-widget-plugin", clock);
    built->set_clock_now([&clock] { return clock.now_ms(); });

    // DI scopes (AVUI-PLG-019/020): application calibration + per-widget
    // paint cache; disposal is exact reverse construction order.
    std::vector<std::string> disposal;
    {
        avui::plugins::ServiceContainer app_scope(
            avui::plugins::ServiceScope::Application, "thermometer-app");
        app_scope.register_service(avui::plugins::make_registration<
            CalibrationService>(
            "thermometer.calibration",
            avui::plugins::ServiceScope::Application,
            [](const avui::plugins::ServiceResolver&) {
                return std::make_shared<CalibrationService>(-0.5);
            },
            [&disposal](CalibrationService*) {
                disposal.push_back("calibration");
            },
            "Shared calibration for every thermometer instance."));
        auto* widget_scope = app_scope.create_child(
            avui::plugins::ServiceScope::Widget,
            "boiler-thermometer-scope");
        widget_scope->register_service(
            avui::plugins::make_registration<CalibrationService>(
                "thermometer.paint-cache",
                avui::plugins::ServiceScope::Widget,
                [](const avui::plugins::ServiceResolver& resolver) {
                    auto calibration = std::static_pointer_cast<
                        CalibrationService>(
                        resolver.resolve("thermometer.calibration"));
                    return std::make_shared<CalibrationService>(
                        calibration->offset_);
                },
                [&disposal](CalibrationService*) {
                    disposal.push_back("paint-cache");
                },
                "Per-widget paint cache resolved against calibration."));
        auto calibration = std::static_pointer_cast<CalibrationService>(
            widget_scope->resolve("thermometer.calibration"));
        // Resolving the cache constructs it after its dependency, so the
        // deterministic disposal order is exact reverse construction.
        auto cache = std::static_pointer_cast<CalibrationService>(
            widget_scope->resolve("thermometer.paint-cache"));
        verdict["di_calibration_offset"] = calibration->offset_;
        verdict["di_cache_offset"] = cache->offset_;
        widget_scope->close();
        app_scope.close();
    }
    // The child scope closed first; within each scope, disposal runs in
    // reverse construction order (cache before calibration service).
    verdict["di_disposal_order"] = disposal;

    avui::WidgetTree::Config tree_config;
    tree_config.queue = &application.queue();
    tree_config.scheduler = &application.scheduler();
    tree_config.address_prefix =
        "avui://app/custom-widget-plugin/view/main/widget/";
    avui::WidgetTree tree(std::move(tree_config));
    tree.mount_root(std::move(built_owner));
    application.drain(4096);

    nlohmann::json frames = nlohmann::json::object();
    std::vector<std::pair<std::string, std::vector<std::string>>> order;
    const auto capture = [&frames, &order](const std::string& name,
                                           std::vector<std::string> rows) {
        frames[name] = rows;
        order.emplace_back(name, std::move(rows));
    };
    capture("empty", render_rows(tree, kViewport));

    application.scheduler().call_later(
        250, [&built, &clock] { built->publish_sample(42.5, clock.now_ms()); });
    capture("loading", render_rows(tree, kViewport));
    clock.advance_ms(250);
    application.drain(4096);
    capture("fresh", render_rows(tree, kViewport));

    clock.advance_ms(kFreshnessMs + 1);
    capture("stale", render_rows(tree, kViewport));

    built->publish_sample(-12.0, clock.now_ms());
    capture("error", render_rows(tree, kViewport));
    built->publish_sample(64.0, clock.now_ms(), true);
    capture("degraded", render_rows(tree, kViewport));

    const avui::Size tiny{10, 3};
    capture("too-small", render_rows(tree, tiny));

    verdict["paint_twice_identical"] =
        render_rows(tree, kViewport) == frames["degraded"];

    tree.shutdown_unmount_all();
    application.run_shutdown("example complete");

    verdict["frames"] = frames;
    for (const auto& [name, rows] : order) {
        std::printf("--- %s ---\n", name.c_str());
        for (const std::string& row : rows) {
            std::printf("%s\n", row.c_str());
        }
    }
    return verdict;
}

nlohmann::json run_persistence_matrix() {
    nlohmann::json verdict = nlohmann::json::object();
    bool ok = true;
    avui::WidgetRegistry registry = full_registry(&ok);
    verdict["registration_ok"] = ok;
    if (!ok) {
        return verdict;
    }

    avui::WidgetConfig widget_config;
    widget_config.id = kStableId;
    auto owner = registry.create(kWidgetName, widget_config);
    auto* widget = dynamic_cast<Thermometer*>(owner.get());
    if (widget == nullptr) {
        verdict["factory_is_widget"] = false;
        return verdict;
    }
    widget->publish_sample(88.8, 0);
    widget->set_scale("fahrenheit");

    const auto registration = thermometer_registration();
    avui::persistence::WidgetStateCaptureObject object;
    object.stable_id = kStableId;
    object.widget_type = registration.name;
    object.state_version = registration.state_version;
    object.fields = registration.persisted_fields;
    object.values = {{"reading", widget->reading()},
                     {"scale", widget->scale()}};
    const auto captured =
        avui::persistence::capture_widget_state_section({object});
    verdict["capture_ok"] = captured.section.has_value() &&
                            captured.diagnostics.empty();
    if (!captured.section.has_value()) {
        return verdict;
    }

    avui::persistence::SnapshotEnvelope envelope;
    envelope.snapshot_id = "snap-thermometer-1";
    envelope.app = "dev.example.thermometer";
    envelope.created_ms = 1;
    envelope.app_version = "1.0.0";
    envelope.sections["widget-state"] = *captured.section;
    const std::string encoded = avui::persistence::encode_snapshot(envelope);
    const auto decoded = avui::persistence::decode_snapshot(
        encoded, "dev.example.thermometer");
    verdict["round_trip_bytes"] = encoded.size();
    verdict["decoded_section_fields"] =
        decoded.sections.at("widget-state").fields;

    // v1 snapshot migrates 1→2 (adds `scale`), then applies.
    nlohmann::json v1_fields = nlohmann::json::object();
    v1_fields[kStableId] = {{"type", kWidgetName},
                            {"state_version", 1},
                            {"state", nlohmann::json{{"reading", 17.5}}}};
    avui::persistence::SnapshotSection v1_section{
        "avui.widget-state/v1", 1, v1_fields};
    auto restored = avui::persistence::plan_widget_state_restore(
        v1_section,
        [&registry](std::string_view name) {
            return registry.lookup(name);
        },
        {{kStableId, kWidgetName}});
    verdict["v1_outcomes"] = {restored.outcomes.applied,
                              restored.outcomes.defaulted,
                              restored.outcomes.ignored};
    verdict["v1_migrated"] = restored.filtered_fields[kStableId];
    avui::persistence::SnapshotSection filtered_section{
        "avui.widget-state/v1", 1, restored.filtered_fields};
    const auto plan = avui::persistence::plan_restore(
        "widget-state", filtered_section, restored.objects);
    verdict["v1_mounted_values"] =
        plan.mounted_values.count(kStableId) != 0
            ? plan.mounted_values.at(kStableId)
            : nlohmann::json();

    // v3 (newer than the registration's 2) is rejected with defaults and a
    // named diagnostic (ADR-0004 case #3).
    nlohmann::json v3_fields = nlohmann::json::object();
    v3_fields[kStableId] = {
        {"type", kWidgetName},
        {"state_version", 3},
        {"state", nlohmann::json{{"reading", 5.0}, {"scale", "kelvin"}}}};
    avui::persistence::SnapshotSection v3_section{
        "avui.widget-state/v1", 1, v3_fields};
    auto rejected = avui::persistence::plan_widget_state_restore(
        v3_section,
        [&registry](std::string_view name) {
            return registry.lookup(name);
        },
        {{kStableId, kWidgetName}});
    bool newer_rejected = rejected.outcomes.defaulted == 1;
    for (const auto& diagnostic : rejected.diagnostics) {
        if (diagnostic.code ==
            avui::persistence::WidgetStateDiagnosticCode::
                UnsupportedNewerVersion) {
            newer_rejected = newer_rejected &&
                             diagnostic.message.find("3") !=
                                 std::string::npos;
        }
    }
    verdict["v3_newer_rejected"] = newer_rejected;

    // Round-trip identity: capture → decode → capture-again equality.
    verdict["capture_round_trip_identical"] =
        decoded.sections.at("widget-state").fields ==
        captured.section->fields;
    return verdict;
}

} // namespace

int main() {
    nlohmann::json headless;
    nlohmann::json persistence;
    int exit_code = 0;
    try {
        headless = run_headless_scenario();
        persistence = run_persistence_matrix();
    } catch (const avui::Error& error) {
        std::fprintf(stderr, "custom widget contract failed: %s\n",
                     error.code().c_str());
        exit_code = 1;
    }
    if (exit_code != 0) {
        return exit_code;
    }
    nlohmann::json summary;
    summary["application"] = "custom-widget-plugin";
    summary["widget"] = kWidgetName;
    summary["state_version"] = 2;
    summary["headless"] = headless;
    summary["persistence"] = persistence;
    std::printf("--- summary ---\n%s\n", summary.dump(2).c_str());

    const bool complete =
        headless.value("registration_ok", false) &&
        headless.value("inert_plan_ok", false) &&
        headless.value("factory_calls_during_planning", -1) == 0 &&
        headless.value("factory_is_widget", false) &&
        headless.value("factory_calls_total", -1) >= 1 &&
        headless.value("di_disposal_order",
                       std::vector<std::string>{}) ==
                std::vector<std::string>({"paint-cache", "calibration"}) &&
        headless.value("di_cache_offset", 0.0) == -0.5 &&
        headless.value("paint_twice_identical", false) &&
        persistence.value("capture_ok", false) &&
        persistence.value("v1_outcomes", std::vector<int>{}) ==
            std::vector<int>({1, 0, 0}) &&
        persistence.value("v1_migrated", nlohmann::json()) ==
            nlohmann::json({{"reading", 17.5}, {"scale", "celsius"}}) &&
        persistence.value("v3_newer_rejected", false) &&
        persistence.value("capture_round_trip_identical", false);
    if (!complete) {
        std::fprintf(stderr, "custom widget contract outcomes incomplete\n");
        return 1;
    }
    return 0;
}
