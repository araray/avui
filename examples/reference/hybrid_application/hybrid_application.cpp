// Hybrid application — B07-R2 reference application, C++ realization
// (Table 16.14 row 6). Mirrors hybrid_application.py.
//
// Scenario families (Table 16.6, cited by Table 16.14): AC-CONFIG
// (declarative avui.app/v1 shell, controlled plugin discovery, typed
// validation error with source location) and AC-PERSIST (declared
// persistent field exercised through live snapshot.capture/restore).
//
// Flow on public APIs only: the shell document (shell.yaml in this
// directory) owns layout/bindings/commands/keymaps/persistence; an entry
// document is discovered from a staged configured root under an allowlist
// and trusted package (AVUI-PLG-008/013); the plugin-sourced lamp widget
// factory and a scripted hybrid-timeline provider are code-registered
// into the exact registries the catalog snapshots; the declarative host
// runs headlessly on a virtual clock through the scripted state timeline
// (empty/loading/fresh/stale/degraded — degraded retains the last sample
// by design); snapshot.capture/restore round-trips the lamp's declared
// persistent field; an unresolvable widget type reports AVC-REGISTRY-TYPE
// with file:line:column; a below-minimum viewport takes the shared
// too-small posture.
//
// Execution posture (ADR-0006): in-process trusted code only; no
// out-of-process plugin isolation boundary exists in this build.
//
// Build against the installed AVUI C++ package (see CMakeLists.txt):
//   cmake -S examples/reference/hybrid_application \
//         -B build-hybrid -DCMAKE_PREFIX_PATH=<installed-avui-prefix>
//   cmake --build build-hybrid && ./build-hybrid/hybrid_application

#include <chrono>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/backend/headless.hpp>
#include <avui/config/provider_runtime.hpp>
#include <avui/config/runtime.hpp>
#include <avui/config/runtime_host.hpp>
#include <avui/config/source.hpp>
#include <avui/config/validation.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/core/error.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/provider.hpp>
#include <avui/data/registry.hpp>
#include <avui/layout/fallback.hpp>
#include <avui/plugins/manager.hpp>
#include <avui/runtime/scheduler.hpp>
#include <avui/widget/property.hpp>
#include <avui/widget/registry.hpp>
#include <avui/widgets/builtins.hpp>

namespace fs = std::filesystem;

namespace {

constexpr std::string_view kAppId = "dev.example.hybrid";
constexpr std::string_view kApplicationAddress = "avui://app/dev.example.hybrid";
constexpr std::string_view kLampWidgetName = "hybrid-lamp";
constexpr std::string_view kLampPluginEntry = "widget:com.example.hybrid-lamp";
constexpr std::string_view kTimelineProviderType = "hybrid-timeline";
const avui::Size kViewport{80, 12};

// The scripted provider timeline (mirrors hybrid_application.py).
const std::vector<std::pair<std::string, std::pair<std::string, std::string>>>
    kTimeline = {
        {"empty", {"", ""}},
        {"loading", {"loading", "probing timeline source"}},
        {"fresh", {"fresh", "sample 3 ready"}},
        {"stale",
         {"stale", "\u2205 sample 3 older than the deadline"}},
        {"degraded", {"degraded", "! source unreachable"}},
};

// The plugin-sourced widget: a one-row indicator lamp painting its bound
// text inside brackets (mono-safe marker, config-eligible `text`).
class StatusLamp final : public avui::Widget {
  public:
    explicit StatusLamp(avui::WidgetConfig config)
        : avui::Widget([config] {
              avui::WidgetConfig value = config;
              value.type_name = "Hybrid-lamp";
              value.style_role = "label";
              return value;
          }()) {
        declare_persistence_field({"text", "string", "",
                                   avui::Sensitivity::Public, ""});
    }

    avui::Property<std::string>& text_property() { return text_; }
    const std::string& text() const { return text_.get(); }

    avui::Size on_measure(avui::layout::LayoutContext&,
                          avui::Size available) override {
        return avui::Size{std::min<std::int32_t>(72, available.width), 1};
    }

    void on_paint(avui::Painter& painter) const override {
        const avui::Rect content = content_rect();
        if (content.size.width <= 0 || content.size.height <= 0) {
            return;
        }
        painter.write_text(
            avui::Point{content.origin.x, content.origin.y},
            "[lamp " + text_.get() + "]", resolved_style());
    }

  private:
    avui::Property<std::string> text_{
        &properties(), "text", [] {
            avui::PropertyDeclaration<std::string> declaration;
            declaration.initial = "";
            declaration.invalidation = avui::InvalidationClass::Paint;
            declaration.config_eligible = true;
            return declaration;
        }()};
};

// A code-registered pull provider with a fixed step sequence.
class TimelineProvider final : public avui::data::Provider {
  public:
    explicit TimelineProvider(avui::data::ProviderConfig config)
        : avui::data::Provider(std::move(config)) {}

    avui::data::PollResult poll() override {
        const auto& step = kTimeline[std::min(step_, kTimeline.size() - 1)];
        ++step_;
        std::fprintf(stderr, "[timeline poll %zu -> %s]\n", step_,
                     step.first.c_str());
        if (step.first == "empty") {
            avui::data::PollResult result;
            result.ok = true;
            result.no_sample = true;
            return result;
        }
        avui::data::PollResult result;
        result.ok = true;
        result.value = {{"state", step.second.first},
                        {"text", step.second.second}};
        result.degraded = step.first == "degraded";
        return result;
    }

  private:
    std::size_t step_ = 0;
};

nlohmann::json lamp_config_schema() {
    return nlohmann::json{
        {"$id", "avui.widget/hybrid-lamp.config/v1"},
        {"type", "object"},
        {"required", nlohmann::json::array({"type", "id"})},
        {"additionalProperties", false},
        {"properties",
         nlohmann::json{
             {"type", nlohmann::json{{"const", "hybrid-lamp"}}},
             {"id", nlohmann::json{{"type", "string"},
                                   {"minLength", 1},
                                   {"maxLength", 128}}},
             {"text",
              nlohmann::json{{"type", "string"},
                             {"x-avui-binding", "write"}}}}}};
}

std::unique_ptr<avui::Widget> make_lamp(avui::WidgetConfig config) {
    return std::make_unique<StatusLamp>(std::move(config));
}

avui::WidgetRegistry widget_registry(bool* ok) {
    avui::WidgetRegistry registry;
    *ok &= avui::widgets::register_builtin_widgets(registry).ok;
    avui::WidgetRegistration registration;
    registration.name = kLampWidgetName;
    registration.type_name = "Hybrid-lamp";
    registration.config_schema = "avui.widget/hybrid-lamp.config/v1";
    registration.config_schema_document = lamp_config_schema();
    registration.origin = "plugin:com.example.hybrid";
    registration.configured_factory = +&make_lamp;
    *ok &= registry.add(std::move(registration)).ok;
    return registry;
}

avui::data::ProviderRegistry provider_registry(bool* ok) {
    avui::data::ProviderRegistry registry =
        avui::data::make_core_provider_registry();
    avui::data::ProviderRegistration registration;
    registration.name = kTimelineProviderType;
    registration.mode = avui::data::ProviderMode::Pull;
    registration.default_merge = "replace";
    registration.origin = "app";
    registration.factory =
        [](avui::data::ProviderConfig config, const nlohmann::json&,
           avui::data::ProviderFactoryServices) {
            return std::make_unique<TimelineProvider>(std::move(config));
        };
    *ok &= registry.add(std::move(registration)).ok;
    return registry;
}

nlohmann::json entry_document() {
    return nlohmann::json::array({nlohmann::json{
        {"apiStability", "stable"},
        {"capabilities", nlohmann::json::array()},
        {"configSchema", "avui:empty"},
        {"factoryStatus", "in-process"},
        {"framework", ">=0.0.0"},
        {"kind", "widgets"},
        {"name", kLampPluginEntry},
        {"origin",
         nlohmann::json{{"package", "com.example.hybrid"},
                        {"publisher", "example-labs"},
                        {"path", "<plugin-root>"}}},
        {"priority", 0},
        {"schema", "avui.registry-entry/v1"},
        {"status", "active"},
        {"summary", "One-row status lamp widget for the hybrid shell."},
        {"trustIsolation", "in-process-trusted"},
        {"version", "1.0.0"}}});
}

fs::path stage_entry_document(const fs::path& root) {
    fs::create_directories(root);
    const fs::path target = root / "com.example.hybrid.avui-entry.json";
    std::ofstream stream(target);
    stream << entry_document().dump() << '\n';
    stream.close();
    std::error_code ignored;
    fs::permissions(root, fs::perms::owner_all, ignored);
    fs::permissions(target, fs::perms::owner_read | fs::perms::owner_write,
                    ignored);
    return target;
}

std::string read_shell_source(const fs::path& example_dir) {
    std::ifstream stream(example_dir / "shell.yaml");
    if (!stream) {
        throw avui::Error(
            "hybrid shell document is missing",
            avui::Error::Options{
                .code = "config.source",
                .context = nlohmann::json{{"path", example_dir.string()}},
            });
    }
    return std::string(std::istreambuf_iterator<char>(stream),
                       std::istreambuf_iterator<char>());
}

std::vector<std::string> frame_rows(const avui::backend::HeadlessBackend&
                                        backend) {
    std::vector<std::string> rows;
    std::string text = backend.plain_text();
    std::size_t start = 0;
    while (start <= text.size()) {
        const std::size_t end = text.find('\n', start);
        const std::string row =
            text.substr(start, end == std::string::npos ? std::string::npos
                                                        : end - start);
        const std::size_t last = row.find_last_not_of(' ');
        if (last != std::string::npos) {
            rows.push_back(row.substr(0, last + 1));
        }
        if (end == std::string::npos) {
            break;
        }
        start = end + 1;
    }
    return rows;
}

struct HybridVerdict {
    nlohmann::json discovery;
    nlohmann::json session;
    nlohmann::json frames;
    std::vector<std::pair<std::string, std::vector<std::string>>> order;
    std::string error_state;
    bool registration_ok = false;
};

void advance(avui::config::DeclarativeRuntimeHost& host,
             avui::VirtualClock& clock,
             const avui::backend::HeadlessBackend& backend,
             const std::string& name, HybridVerdict& verdict) {
    (void)host.providers().manager().request_refresh("timeline");
    // Virtual-clock pacing satisfies the frame pipeline's target-fps
    // interval deterministically (no wall time anywhere).
    for (int i = 0; i < 4; ++i) {
        clock.advance_ms(50);
        host.session().run_cycle();
    }
    verdict.frames[name] = frame_rows(backend);
    verdict.order.emplace_back(name, verdict.frames[name]);
    const auto* provider = host.providers().find("timeline");
    std::string state;
    if (provider != nullptr) {
        state = std::string(avui::data::to_string(provider->state()));
    }
    verdict.session["provider_states"].push_back(state);
}

std::optional<avui::control::ControlOutcome> submit_control(
    avui::config::DeclarativeRuntimeHost& host,
    avui::VirtualClock& clock, const std::string& method,
    nlohmann::json arguments = nlohmann::json::object()) {
    // The completion may fire on a later queue drain than this call, so
    // it must own its storage (no stack capture).
    auto outcomes =
        std::make_shared<std::vector<avui::control::ControlOutcome>>();
    avui::control::ControlEnvelope envelope;
    envelope.id = "hybrid-" + method;
    envelope.method = method;
    envelope.target = std::string(kApplicationAddress);
    envelope.arguments = std::move(arguments);
    envelope.trace_id = "trace-hybrid-" + method;
    envelope.capability_token = "internal";
    envelope.session_id = "internal";
    envelope.cancellation_token = "cancel-hybrid-" + method;
    if (!host.control().submit(
            std::move(envelope),
            [outcomes](avui::control::ControlOutcome outcome) {
                outcomes->push_back(std::move(outcome));
            })) {
        return std::nullopt;
    }
    for (int i = 0; i < 32 && outcomes->empty(); ++i) {
        clock.advance_ms(50);
        host.session().run_cycle();
    }
    if (outcomes->empty()) {
        return std::nullopt;
    }
    return std::move(outcomes->front());
}

} // namespace

int main(int argc, char** argv) {
    const fs::path example_dir = argc > 1
                                     ? fs::path(argv[1])
                                     : fs::path(
                                           "examples/reference/"
                                           "hybrid_application");
    const fs::path staging = fs::temp_directory_path() /
                             ("hybrid-cpp-" +
                              std::to_string(std::chrono::steady_clock::now()
                                                 .time_since_epoch()
                                                 .count()));
    HybridVerdict verdict;

    try {
        // --- controlled discovery over a staged configured root ---------
        const fs::path root = staging / "plugin-root";
        stage_entry_document(root);
        avui::plugins::AdmissionPolicy policy;
        policy.framework_version = "1.0.0";
        policy.granted_capabilities = {"plugins.load"};
        policy.trusted_packages = {"com.example.hybrid"};
        avui::plugins::PluginManager manager(policy);
        avui::plugins::PluginDiscoveryOptions options;
        options.roots = {root};
        options.allowlist = {std::string(kLampPluginEntry)};
        const auto report = manager.discover(options);
        verdict.discovery = {
            {"discovered_files", report.discovered_files},
            {"registered", report.registered},
            {"widgets_registered", manager.registries().widgets().size()},
        };

        // --- code-registered components + declarative shell -------------
        bool ok = true;
        avui::WidgetRegistry widgets = widget_registry(&ok);
        avui::data::ProviderRegistry providers = provider_registry(&ok);
        verdict.registration_ok = ok;
        if (!ok) {
            throw avui::Error(
                "hybrid component registration failed",
                avui::Error::Options{.code = "config.registry"});
        }

        // AC-CONFIG error state: unresolvable type with source location.
        {
            const std::string broken =
                "schema: avui.app/v1\n"
                "application: {name: Broken, id: dev.example.broken, "
                "profile: core}\n"
                "views: {main: {children: [{type: hybrid-missing, id: "
                "ghost}]}}\n";
            auto parsed = avui::config::parse_app_source(broken,
                                                         "broken.yaml");
            avui::config::RegistryValidationOptions registry_options;
            registry_options.catalog =
                avui::config::declarative_catalog(widgets, providers);
            const auto result = avui::config::validate_app_registry(
                std::move(*parsed.document), std::move(registry_options));
            for (const auto& diagnostic : result.diagnostics) {
                if (diagnostic.code == "AVC-REGISTRY-TYPE") {
                    verdict.error_state =
                        std::string(diagnostic.code) + " at " +
                        diagnostic.location.file + ":" +
                        std::to_string(diagnostic.location.line) + ":" +
                        std::to_string(diagnostic.location.column);
                    break;
                }
            }
        }

        const std::string shell_source = read_shell_source(example_dir);
        auto parsed = avui::config::parse_app_source(shell_source,
                                                     "shell.yaml");
        avui::config::ConstructionPlanOptions plan_options;
        plan_options.catalog =
            avui::config::declarative_catalog(widgets, providers);
        auto built = avui::config::build_app_construction_plan(
            std::move(*parsed.document), std::move(plan_options));
        if (!built.ok() || !built.plan.has_value()) {
            throw avui::Error(
                "hybrid shell construction plan failed",
                avui::Error::Options{.code = "config.construction"});
        }

        avui::VirtualClock clock;
        avui::backend::HeadlessBackend backend(
            avui::backend::HeadlessBackend::Config{
                kViewport, "hybrid-shell", 8});
        avui::config::RuntimeHostConfig host_config;
        host_config.activate_providers = true;
        host_config.widget_registry = &widgets;
        host_config.providers.registry = &providers;
        avui::config::DeclarativeRuntimeHost host(
            std::move(*built.plan), backend, clock, std::move(host_config));

        host.start();
        clock.advance_ms(50);
        host.session().run_cycle();
        verdict.frames["empty"] = frame_rows(backend);
        verdict.order.emplace_back("empty", verdict.frames["empty"]);

        advance(host, clock, backend, "loading", verdict);
        advance(host, clock, backend, "fresh", verdict);

        // AC-PERSIST: capture at the fresh step, advance, restore.
        auto captured = submit_control(host, clock, "snapshot.capture");
        verdict.session["snapshot_captured"] =
            captured.has_value() && captured->ok();
        std::string address;
        if (captured.has_value() && captured->ok()) {
            address = captured->result->value("snapshot", "");
            verdict.session["snapshot_address_assigned"] = !address.empty();
            if (auto* lamp = dynamic_cast<StatusLamp*>(
                    host.widgets().find("lamp"))) {
                verdict.session["captured_lamp"] = lamp->text();
            }
        }

        advance(host, clock, backend, "stale", verdict);
        advance(host, clock, backend, "degraded", verdict);

        if (!address.empty()) {
            auto restored = submit_control(
                host, clock, "snapshot.restore",
                nlohmann::json{{"snapshot", address}});
            verdict.session["snapshot_restored"] =
                restored.has_value() && restored->ok();
            clock.advance_ms(50);
            host.session().run_cycle();
            verdict.frames["restored"] = frame_rows(backend);
            verdict.order.emplace_back("restored",
                                       verdict.frames["restored"]);
            if (auto* lamp = dynamic_cast<StatusLamp*>(
                    host.widgets().find("lamp"))) {
                verdict.session["lamp_after_restore"] = lamp->text();
            }
        }
        verdict.session["persistence"] = {
            {"enabled",
             host.persistence_inspection().value("enabled", false)},
            {"active", host.persistence_inspection().value("active", false)},
        };
        (void)host.request_shutdown("example complete");
        clock.advance_ms(50);
        host.session().run_cycle();
    } catch (const avui::Error& error) {
        std::fprintf(stderr, "hybrid application failed: %s\n",
                     error.code().c_str());
        std::error_code ignored;
        fs::remove_all(staging, ignored);
        return 1;
    }
    std::error_code ignored;
    fs::remove_all(staging, ignored);

    // Shared too-small posture (AVUI-LAY-007): below the 20x5 minimum the
    // embedding presents the one-line message instead of a clipped frame.
    const std::string message(avui::layout::kTooSmallMessage);
    const avui::Size tiny{12, 4};
    const auto padding =
        (tiny.width - static_cast<std::int32_t>(message.size())) / 2;
    verdict.frames["too-small"] = std::vector<std::string>{
        std::string(padding > 0 ? padding : 0, ' ') + message};
    verdict.order.emplace_back("too-small",
                               verdict.frames["too-small"]);

    for (const auto& [name, rows] : verdict.order) {
        std::printf("--- %s ---\n", name.c_str());
        for (const std::string& row : rows) {
            std::printf("%s\n", row.c_str());
        }
    }
    nlohmann::json summary;
    summary["application"] = "hybrid-shell";
    summary["registration_ok"] = verdict.registration_ok;
    summary["discovery"] = verdict.discovery;
    summary["error_state"] = verdict.error_state;
    summary["session"] = verdict.session;
    summary["frames"] = verdict.frames;
    std::printf("--- summary ---\n%s\n", summary.dump(2).c_str());

    const bool complete =
        verdict.registration_ok &&
        verdict.discovery.value("discovered_files", 0) == 1 &&
        verdict.discovery.value("registered", std::vector<std::string>{}) ==
            std::vector<std::string>{std::string(kLampPluginEntry)} &&
        verdict.error_state.rfind("AVC-REGISTRY-TYPE at broken.yaml", 0) ==
            0 &&
        verdict.session.value("snapshot_captured", false) &&
        verdict.session.value("snapshot_restored", false) &&
        verdict.session.value("captured_lamp", "") == "sample 3 ready" &&
        verdict.session.value("lamp_after_restore", "") == "sample 3 ready";
    if (!complete) {
        std::fprintf(stderr, "hybrid application outcomes incomplete\n");
        return 1;
    }
    return 0;
}
