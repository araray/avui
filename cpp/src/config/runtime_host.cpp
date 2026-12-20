// ConstructionPlan -> mounted Application/RuntimeSession composition.
#include <avui/config/runtime_host.hpp>

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdlib>
#include <deque>
#include <exception>
#include <iomanip>
#include <limits>
#include <map>
#include <memory>
#include <random>
#include <set>
#include <sstream>
#include <thread>
#include <utility>

#include <avui/commands/commands.hpp>
#include <avui/config/binding_runtime.hpp>
#include <avui/config/command_runtime.hpp>
#include <avui/config/model_runtime.hpp>
#include <avui/config/persistence_runtime.hpp>
#include <avui/config/runtime.hpp>
#include <avui/config/transform_runtime.hpp>
#include <avui/control/dispatcher.hpp>
#include <avui/control/approval.hpp>
#include <avui/control/audit.hpp>
#include <avui/control/policy.hpp>
#include <avui/control/remembered_policy.hpp>
#include <avui/control/session.hpp>
#include <avui/control/runtime_objects.hpp>
#include <avui/core/address.hpp>
#include <avui/events/channels.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/layout/engine.hpp>
#include <avui/persistence/capture.hpp>
#include <avui/persistence/audit_storage.hpp>
#include <avui/persistence/storage.hpp>
#include <avui/persistence/widget_state.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/runtime/session.hpp>
#include <avui/style/engine.hpp>
#include <avui/tags/index.hpp>
#include <avui/tags/selection.hpp>
#include <avui/text/utf8.hpp>
#include <avui/widget/registry.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/agent_composer.hpp>
#include <avui/widgets/agent_transcript.hpp>
#include <avui/widgets/agent_approval.hpp>
#include <avui/widgets/builtins.hpp>
#include <avui/widgets/containers.hpp>
#include <avui/widgets/dialog.hpp>

namespace avui::config {
namespace {

class ControlObjectApprovalPreviewService final
    : public widgets::ApprovalPreviewService {
  public:
    explicit ControlObjectApprovalPreviewService(
        std::shared_ptr<control::ControlObjectResolver> resolver)
        : resolver_(std::move(resolver)) {}

    std::optional<widgets::ApprovalPreview>
    resolve(std::string_view reference) const override {
        if (resolver_ == nullptr) {
            return std::nullopt;
        }
        const auto object = resolver_->get(reference);
        if (!object.has_value()) {
            return std::nullopt;
        }
        const nlohmann::json& state = object->state;
        const auto string_member = [&state](std::string_view name)
            -> std::optional<std::string> {
            const auto found = state.find(std::string(name));
            return found == state.end() || !found->is_string()
                       ? std::optional<std::string>{}
                       : std::optional<std::string>{
                             found->get<std::string>()};
        };
        for (const std::string_view key : {"unified_diff", "diff"}) {
            if (auto content = string_member(key)) {
                return widgets::ApprovalPreview{
                    widgets::ApprovalPreviewKind::UnifiedDiff,
                    "Proposed mutation", std::move(*content)};
            }
        }
        for (const std::string_view key : {"preview", "text"}) {
            if (auto content = string_member(key)) {
                return widgets::ApprovalPreview{
                    widgets::ApprovalPreviewKind::Text,
                    "Preview of " + object->address, std::move(*content)};
            }
        }
        return widgets::ApprovalPreview{
            widgets::ApprovalPreviewKind::Text,
            "Preview of " + object->address, state.dump(2)};
    }

  private:
    std::shared_ptr<control::ControlObjectResolver> resolver_;
};

std::string error_message(std::string_view path, std::string_view detail) {
    std::string message = "avui declarative runtime host";
    if (!path.empty()) {
        message += " at '";
        message += path;
        message += "'";
    }
    message += ": ";
    message += detail;
    return message;
}

[[noreturn]] void fail(std::string path, std::string detail) {
    throw RuntimeHostError(std::move(path), std::move(detail));
}

[[noreturn]] void fail(std::string path, std::string detail,
                       bool environment_error) {
    throw RuntimeHostError(std::move(path), std::move(detail),
                           environment_error);
}

const nlohmann::json& require_object_member(const nlohmann::json& object,
                                            std::string_view member,
                                            std::string_view path) {
    const auto found = object.find(std::string(member));
    if (found == object.end() || !found->is_object()) {
        fail(std::string(path), "must be an object");
    }
    return *found;
}

std::string runtime_instance_id() {
    static std::atomic<std::uint64_t> sequence{0};
    const auto tick =
        std::chrono::system_clock::now().time_since_epoch().count();
    return "runtime-" + std::to_string(tick) + "-" + std::to_string(++sequence);
}

std::uint64_t wall_time_ms() {
    const auto value = std::chrono::duration_cast<std::chrono::milliseconds>(
                           std::chrono::system_clock::now().time_since_epoch())
                           .count();
    return value < 0 ? 0u : static_cast<std::uint64_t>(value);
}

std::string snapshot_id() {
    static std::atomic<std::uint64_t> sequence{0};
    return "snap-" + std::to_string(wall_time_ms()) + "-" +
           std::to_string(++sequence);
}

bool valid_agent_session_id(std::string_view identifier) {
    return !identifier.empty() &&
           identifier.find('\0') == std::string_view::npos &&
           text::is_valid_utf8(identifier) &&
           text::decode_to_utf32(identifier).size() <= 256;
}

std::string new_agent_session_id(
    const std::function<std::string()>& factory = {}) {
    std::string identifier;
    if (factory) {
        identifier = factory();
    } else {
        std::random_device source;
        std::ostringstream output;
        output << "sess_" << std::hex << std::setfill('0');
        for (std::size_t index = 0; index < 24; ++index) {
            output << std::setw(2) << (source() & 0xffu);
        }
        identifier = output.str();
    }
    if (!valid_agent_session_id(identifier)) {
        fail("/runtime/agent-session/id",
             "session ID factory must return non-empty bounded UTF-8 text");
    }
    return identifier;
}

bool agent_parameter_matches(const nlohmann::json& value,
                             const nlohmann::json& fallback) {
    if (fallback.is_null()) {
        return true;
    }
    if (fallback.is_boolean()) {
        return value.is_boolean();
    }
    if (fallback.is_number()) {
        return value.is_number();
    }
    if (fallback.is_string()) {
        return value.is_string();
    }
    if (fallback.is_array()) {
        return value.is_array();
    }
    if (!fallback.is_object() || !value.is_object()) {
        return false;
    }
    for (const auto& [key, member] : value.items()) {
        const auto expected = fallback.find(key);
        if (expected == fallback.end() ||
            !agent_parameter_matches(member, *expected)) {
            return false;
        }
    }
    return true;
}

bool persistence_enabled(const ConstructionPlan& plan,
                         const RuntimeHostConfig& config) {
    if (config.persistence_enabled.has_value()) {
        return *config.persistence_enabled;
    }
    const auto settings = plan.value.find("effective_settings");
    if (settings == plan.value.end() || !settings->is_object()) {
        return true;
    }
    const auto declared = settings->find("persist");
    if (declared == settings->end()) {
        return true;
    }
    if (!declared->is_boolean()) {
        fail("/effective_settings/persist", "must be a boolean");
    }
    return declared->get<bool>();
}

persistence::SnapshotStorageConfig
persistence_storage_config(const ConstructionPlan& plan,
                           const RuntimeHostConfig& config, std::string app) {
    persistence::SnapshotStorageConfig selected;
    selected.app = std::move(app);
    selected.instance_id = config.persistence_instance_id.empty()
                               ? runtime_instance_id()
                               : config.persistence_instance_id;
    const auto declared = plan.value.find("persistence");
    if (declared != plan.value.end() && declared->is_object()) {
        const auto path = declared->find("path");
        if (path != declared->end()) {
            if (!path->is_string()) {
                fail("/persistence/path", "must be a string");
            }
            selected.state_path = path->get<std::string>();
        }
        const auto maximum = declared->find("max_size_bytes");
        if (maximum != declared->end()) {
            if (!maximum->is_number_unsigned() &&
                !maximum->is_number_integer()) {
                fail("/persistence/max_size_bytes", "must be an integer");
            }
            try {
                selected.max_size_bytes = maximum->get<std::size_t>();
            } catch (const std::exception& error) {
                fail("/persistence/max_size_bytes", error.what());
            }
        }
        const auto multi = declared->find("multi_instance");
        if (multi != declared->end()) {
            if (!multi->is_string()) {
                fail("/persistence/multi_instance", "must be a string");
            }
            const std::string spelling = multi->get<std::string>();
            if (spelling == "disable") {
                selected.multi_instance =
                    persistence::MultiInstancePolicy::Disable;
            } else if (spelling == "per-instance") {
                selected.multi_instance =
                    persistence::MultiInstancePolicy::PerInstance;
            } else {
                fail("/persistence/multi_instance",
                     "must be 'disable' or 'per-instance'");
            }
        }
    }
    if (config.state_path.has_value()) {
        selected.state_path = config.state_path;
    }
    return selected;
}

WidgetStateRestorePolicy
widget_state_policy(const ConstructionPlan& plan,
                    const RuntimeHostConfig& config) {
    WidgetStateRestorePolicy policy;
    const auto declared = plan.value.find("persistence");
    if (declared != plan.value.end()) {
        if (!declared->is_object()) {
            fail("/persistence", "must be an object");
        }
        const auto spelling = declared->find("widget_state");
        if (spelling != declared->end()) {
            if (!spelling->is_string() ||
                (spelling->get_ref<const std::string&>() != "off" &&
                 spelling->get_ref<const std::string&>() != "capture")) {
                fail("/persistence/widget_state",
                     "must be 'off' or 'capture'");
            }
            policy.enabled = spelling->get_ref<const std::string&>() ==
                             "capture";
        }
        const auto ceiling = declared->find("max_widget_state_bytes");
        if (ceiling != declared->end()) {
            if (!ceiling->is_number_unsigned() ||
                ceiling->get<std::uint64_t>() <
                    persistence::kMinimumMaxWidgetStateBytes) {
                fail("/persistence/max_widget_state_bytes",
                     "must be an integer of at least 1024");
            }
            policy.max_state_bytes = ceiling->get<std::uint64_t>();
        }
    }
    if (config.persistence_widget_state.has_value()) {
        policy.enabled = *config.persistence_widget_state;
    }
    if (config.persistence_max_widget_state_bytes.has_value()) {
        policy.max_state_bytes = *config.persistence_max_widget_state_bytes;
    }
    return policy;
}

std::uint64_t persistence_write_interval_ms(const ConstructionPlan& plan) {
    const auto declared = plan.value.find("persistence");
    if (declared == plan.value.end() || !declared->is_object()) {
        return persistence::kDefaultWriteIntervalMs;
    }
    const auto interval = declared->find("write_interval");
    if (interval == declared->end()) {
        return persistence::kDefaultWriteIntervalMs;
    }
    if (!interval->is_number()) {
        fail("/persistence/write_interval", "must be a number");
    }
    const double seconds = interval->get<double>();
    const double milliseconds = seconds * 1000.0;
    if (!std::isfinite(milliseconds) ||
        milliseconds <
            static_cast<double>(persistence::kMinimumWriteIntervalMs) ||
        milliseconds >
            static_cast<double>(std::numeric_limits<std::uint64_t>::max())) {
        fail("/persistence/write_interval", "is outside the supported range");
    }
    return static_cast<std::uint64_t>(milliseconds);
}

const nlohmann::json* approval_settings(const ConstructionPlan& plan) {
    const auto settings = plan.value.find("effective_settings");
    if (settings == plan.value.end() || !settings->is_object()) {
        return nullptr;
    }
    const auto approvals = settings->find("approvals");
    if (approvals == settings->end()) {
        return nullptr;
    }
    if (!approvals->is_object()) {
        fail("/effective_settings/approvals", "must be an object");
    }
    return &*approvals;
}

bool approval_policy_configured(const ConstructionPlan& plan,
                                const RuntimeHostConfig& config) {
    return config.approval_remembered_allowed ||
           approval_settings(plan) != nullptr;
}

bool remembered_approvals_enabled(const ConstructionPlan& plan,
                                  const RuntimeHostConfig& config) {
    bool declared = false;
    if (const nlohmann::json* approvals = approval_settings(plan)) {
        const auto remembered = approvals->find("remembered");
        if (remembered != approvals->end()) {
            if (!remembered->is_boolean()) {
                fail("/effective_settings/approvals/remembered",
                     "must be a boolean");
            }
            declared = remembered->get<bool>();
        }
    }
    return config.approval_trusted &&
           (config.approval_remembered_allowed || declared);
}

std::int64_t remembered_approval_ttl_ms(const ConstructionPlan& plan) {
    const nlohmann::json* approvals = approval_settings(plan);
    if (approvals == nullptr || !approvals->contains("remembered_ttl_ms")) {
        return control::kDefaultRememberedPolicyTtlMs;
    }
    const auto& value = approvals->at("remembered_ttl_ms");
    if (!value.is_number_integer() && !value.is_number_unsigned()) {
        fail("/effective_settings/approvals/remembered_ttl_ms",
             "must be an integer");
    }
    const std::int64_t selected = value.get<std::int64_t>();
    if (selected < control::kMinimumRememberedPolicyTtlMs ||
        selected > control::kMaximumRememberedPolicyTtlMs) {
        fail("/effective_settings/approvals/remembered_ttl_ms",
             "is outside the supported range");
    }
    return selected;
}

control::ApprovalTimeoutRules approval_timeout_rules(
    const ConstructionPlan& plan, const RuntimeHostConfig& config) {
    control::ApprovalTimeoutRules result;
    const nlohmann::json* approvals = approval_settings(plan);
    if (approvals == nullptr || !approvals->contains("timeouts")) {
        return result;
    }
    const auto& timeouts = approvals->at("timeouts");
    if (!timeouts.is_object()) {
        fail("/effective_settings/approvals/timeouts", "must be an object");
    }
    for (const auto& [request_class, value] : timeouts.items()) {
        if (request_class.rfind("x-", 0) == 0) {
            continue;
        }
        if (!value.is_object() || !value.contains("timeout_ms") ||
            !value.contains("on_timeout") ||
            (!value.at("timeout_ms").is_number_integer() &&
             !value.at("timeout_ms").is_number_unsigned()) ||
            !value.at("on_timeout").is_string()) {
            fail("/effective_settings/approvals/timeouts/" + request_class,
                 "must contain integer timeout_ms and string on_timeout");
        }
        control::ApprovalTimeoutRule rule;
        rule.timeout_ms = value.at("timeout_ms").get<std::int64_t>();
        const std::string verdict =
            value.at("on_timeout").get<std::string>();
        if (verdict == "deny") {
            rule.timeout_default = control::ApprovalVerdict::Deny;
        } else if (verdict == "allow") {
            if (!config.approval_trusted) {
                fail("/effective_settings/approvals/timeouts/" + request_class +
                         "/on_timeout",
                     "allow requires trusted posture");
            }
            rule.timeout_default = control::ApprovalVerdict::Allow;
        } else {
            fail("/effective_settings/approvals/timeouts/" + request_class +
                     "/on_timeout",
                 "must be 'deny' or 'allow'");
        }
        try {
            rule.validate();
        } catch (const std::exception& error) {
            fail("/effective_settings/approvals/timeouts/" + request_class,
                 error.what());
        }
        result.emplace(request_class, rule);
    }
    return result;
}

std::string application_string(const ConstructionPlan& plan,
                               std::string_view member) {
    if (!plan.value.is_object()) {
        fail("", "construction plan must be an object");
    }
    const nlohmann::json& application =
        require_object_member(plan.value, "application", "/application");
    const auto found = application.find(std::string(member));
    if (found == application.end() || !found->is_string() ||
        found->get_ref<const std::string&>().empty()) {
        fail("/application/" + std::string(member),
             "must be a non-empty string");
    }
    return found->get<std::string>();
}

std::string application_version(const ConstructionPlan& plan) {
    const nlohmann::json& application =
        require_object_member(plan.value, "application", "/application");
    const auto found = application.find("version");
    if (found == application.end()) {
        return "0.0.0";
    }
    if (!found->is_string() || found->get_ref<const std::string&>().empty()) {
        fail("/application/version", "must be a non-empty string");
    }
    return found->get<std::string>();
}

std::string select_view(const ConstructionPlan& plan,
                        std::string_view requested) {
    if (!plan.value.is_object()) {
        fail("", "construction plan must be an object");
    }
    const auto views = plan.value.find("views");
    if (views == plan.value.end() || !views->is_array()) {
        fail("/views", "must be an array");
    }
    if (views->empty()) {
        fail("/views", "cannot run an application without a view");
    }
    const nlohmann::json* selected = nullptr;
    std::size_t selected_index = 0;
    for (std::size_t index = 0; index < views->size(); ++index) {
        const nlohmann::json& view = (*views)[index];
        if (!view.is_object() || !view.contains("id") ||
            !view.at("id").is_string()) {
            fail("/views/" + std::to_string(index),
                 "view plan entry requires a string id");
        }
        if ((requested.empty() && index == 0) ||
            (!requested.empty() &&
             view.at("id").get_ref<const std::string&>() == requested)) {
            selected = &view;
            selected_index = index;
            break;
        }
    }
    if (selected == nullptr) {
        fail("/views",
             "selected view '" + std::string(requested) + "' does not exist");
    }
    const auto roots = selected->find("roots");
    const std::string roots_path =
        "/views/" + std::to_string(selected_index) + "/roots";
    if (roots == selected->end() || !roots->is_array()) {
        fail(roots_path, "must be an array");
    }
    if (roots->size() != 1) {
        fail(roots_path,
             "a runnable view requires exactly one root; wrap multiple "
             "children in a stack, dock, or overlay");
    }
    return selected->at("id").get<std::string>();
}

std::uint32_t target_fps(const ConstructionPlan& plan,
                         const RuntimeHostConfig& config) {
    if (config.target_fps.has_value()) {
        if (*config.target_fps < render::PipelineConfig::kMinTargetFps ||
            *config.target_fps > render::PipelineConfig::kMaxTargetFps) {
            fail("/runtime/target_fps", "must be in [1, 120]");
        }
        return *config.target_fps;
    }
    const nlohmann::json& settings = require_object_member(
        plan.value, "effective_settings", "/effective_settings");
    const auto fps = settings.find("target_fps");
    if (fps == settings.end() || !fps->is_number_integer()) {
        fail("/effective_settings/target_fps", "must be an integer");
    }
    const std::int64_t value = fps->get<std::int64_t>();
    if (value < render::PipelineConfig::kMinTargetFps ||
        value > render::PipelineConfig::kMaxTargetFps) {
        fail("/effective_settings/target_fps", "must be in [1, 120]");
    }
    return static_cast<std::uint32_t>(value);
}

InterruptPolicyConfig validate_interrupt_policy(InterruptPolicyConfig policy,
                                                std::string_view path) {
    if (policy.double_press_window_ms <= 0 ||
        policy.double_press_window_ms > 60000) {
        fail(std::string(path) + "/double_press_window_ms",
             "must be in [1, 60000]");
    }
    if (policy.idle_hint.empty() || policy.idle_hint.size() > 4096) {
        fail(std::string(path) + "/idle_hint", "must be 1..4096 bytes");
    }
    if (policy.confirmation_prompt.empty() ||
        policy.confirmation_prompt.size() > 4096) {
        fail(std::string(path) + "/confirmation_prompt",
             "must be 1..4096 bytes");
    }
    return policy;
}

InterruptPolicyConfig interrupt_policy(const ConstructionPlan& plan,
                                       const RuntimeHostConfig& config) {
    if (config.interrupt_policy.has_value()) {
        return validate_interrupt_policy(*config.interrupt_policy,
                                         "/runtime/interrupt");
    }
    InterruptPolicyConfig policy;
    const nlohmann::json& settings = require_object_member(
        plan.value, "effective_settings", "/effective_settings");
    const auto selected = settings.find("interrupt");
    if (selected == settings.end()) {
        return validate_interrupt_policy(std::move(policy),
                                         "/effective_settings/interrupt");
    }
    if (!selected->is_object()) {
        fail("/effective_settings/interrupt", "must be an object");
    }
    const auto boolean = [&selected](std::string_view name, bool fallback) {
        const auto value = selected->find(std::string(name));
        if (value == selected->end()) {
            return fallback;
        }
        if (!value->is_boolean()) {
            fail("/effective_settings/interrupt/" + std::string(name),
                 "must be a boolean");
        }
        return value->get<bool>();
    };
    const auto text = [&selected](std::string_view name, std::string fallback) {
        const auto value = selected->find(std::string(name));
        if (value == selected->end()) {
            return fallback;
        }
        if (!value->is_string()) {
            fail("/effective_settings/interrupt/" + std::string(name),
                 "must be a string");
        }
        return value->get<std::string>();
    };
    policy.enabled = boolean("enabled", policy.enabled);
    policy.last_resort_shutdown_when_confirmation_unavailable =
        boolean("last_resort_shutdown_when_confirmation_unavailable",
                policy.last_resort_shutdown_when_confirmation_unavailable);
    const auto window = selected->find("double_press_window_ms");
    if (window != selected->end()) {
        if (!window->is_number_integer()) {
            fail("/effective_settings/interrupt/double_press_window_ms",
                 "must be an integer");
        }
        policy.double_press_window_ms = window->get<std::int64_t>();
    }
    policy.idle_hint = text("idle_hint", std::move(policy.idle_hint));
    policy.confirmation_prompt =
        text("confirmation_prompt", std::move(policy.confirmation_prompt));
    return validate_interrupt_policy(std::move(policy),
                                     "/effective_settings/interrupt");
}

bool agent_repl_profile(const ConstructionPlan& plan) {
    return application_string(plan, "profile") == "agent-repl";
}

struct InitialTheme {
    style::CompiledTheme theme;
    std::uint64_t source_fingerprint = 0;
};

std::string format_theme_diagnostic(const Diagnostic& diagnostic) {
    std::ostringstream message;
    if (!diagnostic.location.file.empty()) {
        message << diagnostic.location.file << ':' << diagnostic.location.line
                << ':' << diagnostic.location.column << ": ";
    }
    message << to_string(diagnostic.severity) << ' ' << diagnostic.code << ": "
            << diagnostic.message;
    if (diagnostic.suggestion.has_value()) {
        message << "; suggestion: " << *diagnostic.suggestion;
    }
    return message.str();
}

InitialTheme compile_initial_theme(const RuntimeHostConfig& config,
                                   const tags::TypeRegistry& types) {
    if (config.theme.has_value() && config.theme_path.has_value()) {
        fail("/themes",
             "an injected theme and a theme file path are mutually exclusive");
    }
    if (config.theme_path.has_value()) {
        ThemeLoadOptions options;
        options.source_limits = config.theme_source_limits;
        options.force_ascii = config.force_ascii;
        ThemeLoadResult result =
            load_theme_file(*config.theme_path, types, options);
        if (!result.ok()) {
            std::string detail = "initial theme file did not compile";
            const auto diagnostic = std::find_if(
                result.diagnostics.begin(), result.diagnostics.end(),
                [](const Diagnostic& item) {
                    return item.severity == DiagnosticSeverity::Error;
                });
            if (diagnostic != result.diagnostics.end()) {
                detail += ": " + format_theme_diagnostic(*diagnostic);
            }
            fail("/themes", std::move(detail), result.environment_error);
        }
        return InitialTheme{std::move(*result.theme),
                            result.source_fingerprint};
    }

    style::Theme theme;
    if (config.theme.has_value()) {
        theme = *config.theme;
    } else {
        theme.name = "avui-default";
        theme.version = "1.0.0";
        theme.glyph_sets.push_back(style::GlyphSet::light());
        theme.requested_glyph_set = style::GlyphSetKind::Light;
    }
    if (config.force_ascii) {
        theme.requested_glyph_set = style::GlyphSetKind::Ascii;
    }
    style::ThemeCompileResult result = style::compile_theme(theme, &types);
    if (!result.ok()) {
        std::string detail = "initial theme did not compile";
        const auto diagnostic =
            std::find_if(result.diagnostics.begin(), result.diagnostics.end(),
                         [](const style::Diagnostic& item) {
                             return item.severity == style::DiagSeverity::Error;
                         });
        if (diagnostic != result.diagnostics.end()) {
            detail += ": " + diagnostic->code + ": " + diagnostic->message;
        }
        fail("/themes", std::move(detail));
    }
    return InitialTheme{std::move(*result.theme), 0};
}

void default_suspension_activity() {
#if defined(_WIN32)
    const char* command_interpreter = std::getenv("COMSPEC");
    if (command_interpreter == nullptr || *command_interpreter == '\0') {
        throw std::runtime_error(
            "COMSPEC is unavailable; configure suspension_activity");
    }
    const std::string command = "\"" + std::string(command_interpreter) + "\"";
    if (std::system(command.c_str()) == -1) {
        throw std::runtime_error("failed to launch COMSPEC");
    }
#elif defined(SIGTSTP)
    if (std::raise(SIGTSTP) != 0) {
        throw std::runtime_error("failed to suspend the process with SIGTSTP");
    }
#else
    throw std::runtime_error(
        "process suspension is unavailable; configure suspension_activity");
#endif
}

} // namespace

RuntimeHostError::RuntimeHostError(std::string object_path, std::string detail,
                                   bool environment_error)
    : Error(error_message(object_path, detail), [&] {
        Error::Options options;
        options.code = "config.error";
        options.category = ErrorCategory::Config;
        options.remediation = "Correct the configuration and retry construction.";
        return options;
    }()),
      object_path_(std::move(object_path)),
      environment_error_(environment_error) {}

class DeclarativeRuntimeHost::Impl {
  public:
    struct RetainedSnapshot {
        persistence::SnapshotEnvelope snapshot;
        std::string scope;
    };

    Impl(ConstructionPlan plan, backend::Backend& backend, Clock& clock,
         RuntimeHostConfig config)
        : plan_(std::move(plan)), config_(std::move(config)),
          selected_view_id_(select_view(plan_, config_.view_id)),
          application_name_(application_string(plan_, "name")),
          backend_(backend), app_(application_string(plan_, "id"), clock),
          emitter_([this] { return app_.next_sequence(); }, clock,
                   "runtime:declarative-host"),
          commands_(emitter_), focus_(emitter_), router_(emitter_, commands_) {
        if (config_.max_recorded_diagnostics == 0) {
            fail("/runtime/max_recorded_diagnostics", "must be positive");
        }
        agent_model_default_ = declared_agent_model_settings();
        agent_model_settings_ = agent_model_default_;
        // Registration metadata is consulted by persistence restore planning
        // (AVUI-WID-033); the registry must exist before the snapshot is
        // planned. Metadata only — no factory runs here (ADR-0004 §8).
        initialize_registry();
        initialize_persistence();
        initialize_agent_session();
        initialize_graph();
        initialize_runtime();
    }

    ~Impl() {
        // If the UI writer was started, RuntimeSession owns the finally-safe
        // shutdown. Keep every captured service alive until it has run.
        session_.reset();
        if (queue_overflow_observer_ != 0) {
            (void)app_.queue().remove_overflow_observer(
                queue_overflow_observer_);
            queue_overflow_observer_ = 0;
        }
        if (theme_watcher_ != nullptr) {
            theme_watcher_->stop();
        }
        for (const Application::StepHookId id : hooks_) {
            if (id != 0) {
                (void)app_.remove_step_hook(id);
            }
        }
        facade_alive_.reset();
        if (dialogs_.teardown_hook != 0) {
            (void)app_.remove_step_hook(dialogs_.teardown_hook);
            dialogs_.teardown_hook = 0;
        }
        command_graph_.reset();
        binding_graph_.reset();
        interrupts_.reset();
        if (owned_confirmations_ != nullptr) {
            owned_confirmations_->detach();
        }
        control_.reset();
        control_resolver_.reset();
        snapshot_control_.reset();
        owned_approval_previews_.reset();
        approval_previews_ = nullptr;
        control_sessions_.reset();
        approvals_.reset();
        remembered_policy_.reset();
        selections_.reset();
        tree_.reset();
        exports_.close();
        control_audit_.reset();
        audit_store_.reset();
        owned_confirmations_.reset();
        forest_.reset();
        model_graph_.reset();
        provider_graph_.reset();
        transform_graph_.reset();
        theme_watcher_.reset();
        persistence_coalescer_.reset();
        persistence_store_.reset();
    }

    void diagnose(std::string message) {
        if (diagnostics_.size() < config_.max_recorded_diagnostics) {
            diagnostics_.push_back(message);
        }
        if (config_.diagnostic_sink) {
            try {
                config_.diagnostic_sink(std::move(message));
            } catch (...) {
                if (diagnostics_.size() < config_.max_recorded_diagnostics) {
                    diagnostics_.push_back(
                        "runtime diagnostic sink threw; the original "
                        "diagnostic was retained internally");
                }
            }
        }
    }

    // --- application notification & dialog facades (AVUI-WID-058/059) ---

    // Declared before the facade helpers below: parameter lists that name
    // PendingDialog are parsed at their declaration point, unlike member
    // bodies, which see the complete class.
    struct PendingDialog {
        std::shared_ptr<widgets::DialogShowHandle> handle;
        std::string host_id;
        std::string correlation_id;
        std::shared_ptr<std::promise<widgets::DialogCloseResult>> promise;
        widgets::Dialog::CloseCallback on_close;
    };
    struct DialogFacadeState {
        std::deque<PendingDialog> pending;
        std::uint64_t overflow = 0;
        std::uint64_t next_serial = 0;
        Application::StepHookId teardown_hook = 0;
    };
    DialogFacadeState dialogs_;

    bool on_writer_thread() const {
        if (session_ == nullptr || !session_->started()) {
            return true;
        }
        return writer_thread_.has_value() &&
               *writer_thread_ == std::this_thread::get_id();
    }

    void note_writer_thread() noexcept {
        writer_thread_ = std::this_thread::get_id();
    }

    widgets::NotificationCenter* mounted_notification_center() {
        if (tree_ == nullptr || mounted_root_id_.empty()) {
            return nullptr;
        }
        Widget* root = tree_->find(mounted_root_id_);
        if (root == nullptr) {
            return nullptr;
        }
        std::vector<Widget*> stack{root};
        while (!stack.empty()) {
            Widget* widget = stack.back();
            stack.pop_back();
            if (auto* center =
                    dynamic_cast<widgets::NotificationCenter*>(widget);
                center != nullptr && center->mounted()) {
                return center;
            }
            for (std::size_t index = widget->child_count(); index > 0;
                 --index) {
                stack.push_back(widget->child_widget(index - 1));
            }
        }
        return nullptr;
    }

    widgets::NotificationPostResult post_notification(
        std::string message, std::string title,
        widgets::NotificationSeverity severity,
        std::optional<std::int64_t> duration_ms) {
        auto* center = mounted_notification_center();
        if (center == nullptr) {
            Error::Options options;
            options.code = "application.notify.no_center";
            options.scope = ErrorScope::Application;
            options.context = {{"application_id", app_.app_id()}};
            options.remediation =
                "Mount a NotificationCenter in the application view.";
            throw Error(
                "application.notify: no mounted NotificationCenter is "
                "available",
                options);
        }
        widgets::NotificationRequest request;
        request.message = std::move(message);
        request.severity = severity;
        request.title = std::move(title);
        // Nullopt keeps the notification until acknowledged; the engaged
        // facade default (5000 ms) overrides the center-level duration.
        request.duration_ms = duration_ms.value_or(0);
        return center->post(std::move(request));
    }

    static const char* action_role_name(widgets::DialogActionRole role) {
        switch (role) {
        case widgets::DialogActionRole::Default: return "default";
        case widgets::DialogActionRole::Cancel: return "cancel";
        default: return "ordinary";
        }
    }

    static const char* action_variant_name(
        widgets::DialogActionVariant variant) {
        switch (variant) {
        case widgets::DialogActionVariant::Primary: return "primary";
        case widgets::DialogActionVariant::Danger: return "danger";
        default: return "default";
        }
    }

    static void validate_dialog_id(const char* operation,
                                  const std::string& id) {
        if (id.empty()) {
            return;
        }
        if (id.find('\0') != std::string::npos || id.size() > 256) {
            throw std::invalid_argument(
                std::string("avui::DeclarativeRuntimeHost::") + operation +
                ": dialog id must contain 1..256 non-NUL UTF-8 bytes");
        }
    }

    std::shared_ptr<widgets::DialogShowHandle> open_pending_dialog(
        const std::string& title, const std::string& body,
        const std::vector<widgets::DialogAction>& actions,
        const std::string& dismiss_policy, const std::string& id,
        const widgets::Dialog::CloseCallback& on_close,
        const std::shared_ptr<std::promise<widgets::DialogCloseResult>>&
            promise) {
        if (dialogs_.pending.size() >= kMaxPendingDialogs) {
            ++dialogs_.overflow;
            Error::Options options;
            options.code = "application.dialog.pending_overflow";
            options.scope = ErrorScope::Application;
            options.context = {{"application_id", app_.app_id()},
                                {"pending", dialogs_.pending.size()},
                                {"bound", kMaxPendingDialogs}};
            options.remediation =
                "Close or await a pending dialog before opening another.";
            throw Error(
                "DeclarativeRuntimeHost::show_dialog: pending dialog "
                "bound exceeded",
                options);
        }
        const std::uint64_t serial = ++dialogs_.next_serial;
        Widget* owner = tree_ != nullptr && !mounted_root_id_.empty()
                           ? tree_->find(mounted_root_id_)
                           : nullptr;
        const std::string host_id =
            (owner != nullptr ? std::string(owner->id()) + "/"
                               : std::string()) +
            "__app_dialog_" + std::to_string(serial);
        const std::string selected_correlation =
            !id.empty() ? id : "app-dialog-" + std::to_string(serial);
        auto handle =
            std::make_shared<widgets::DialogShowHandle>(selected_correlation);
        PendingDialog entry{handle, host_id, selected_correlation, promise,
                            on_close};
        WidgetConfig config;
        config.id = host_id;
        auto dialog = std::make_unique<widgets::Dialog>(std::move(config));
        dialog->set_title(title);
        dialog->set_body(body);
        dialog->set_modal(true);
        dialog->set_dismiss_policy(dismiss_policy);
        if (!actions.empty()) {
            nlohmann::json specs = nlohmann::json::array();
            for (const widgets::DialogAction& action : actions) {
                specs.push_back(
                    {{"label", action.label},
                     {"command", action.command},
                     {"args", action.args},
                     {"role", action_role_name(action.role)},
                     {"variant", action_variant_name(action.variant)}});
            }
            dialog->set_actions(std::move(specs));
        }
        std::weak_ptr<int> guard = facade_alive_;
        const std::string correlation = selected_correlation;
        dialog->set_close_callback(
            [this, guard, correlation](const widgets::DialogCloseResult& result) {
                if (!guard.expired()) {
                    deliver_pending_result(correlation, result);
                }
            });
        dialogs_.pending.push_back(std::move(entry));
        ensure_dialog_teardown_hook();
        std::exception_ptr failure;
        if (owner == nullptr || !owner->mounted()) {
            failure = std::make_exception_ptr(std::runtime_error(
                "the application tree is not mounted"));
        } else {
            try {
                tree_->mount_owned_overlay_root(*owner, std::move(dialog));
                return handle;
            } catch (...) {
                failure = std::current_exception();
            }
        }
        std::string failure_text;
        try {
            std::rethrow_exception(failure);
        } catch (const std::exception& error) {
            failure_text = error.what();
        } catch (...) {
            failure_text = "non-standard exception";
        }
        retire_pending_slot(selected_correlation);
        Error::Options options;
        options.code = "application.dialog.mount_failed";
        options.scope = ErrorScope::Application;
        options.context = {{"application_id", app_.app_id()},
                            {"correlation_id", selected_correlation},
                            {"host_id", host_id}};
        Error typed("DeclarativeRuntimeHost::show_dialog: dialog '" +
                       selected_correlation +
                       "' could not be presented: " + failure_text,
                   options);
        if (tree_ != nullptr) {
            try {
                tree_->diagnose(typed.serialize());
            } catch (...) {
            }
        }
        handle->fail(typed);
        if (on_close) {
            try {
                on_close(widgets::DialogCloseResult{
                    "failed", std::nullopt, "", selected_correlation,
                    "mount-failed: " + failure_text});
            } catch (const std::exception& error) {
                if (tree_ != nullptr) {
                    try {
                        tree_->diagnose(
                            "application dialog close callback failed: " +
                            std::string(error.what()));
                    } catch (...) {
                    }
                }
            } catch (...) {
            }
        }
        if (promise != nullptr) {
            try {
                promise->set_exception(std::make_exception_ptr(typed));
            } catch (const std::future_error&) {
            }
        }
        return handle;
    }

    void deliver_pending_result(
        const std::string& correlation_id,
        const widgets::DialogCloseResult& incoming) {
        const auto found = std::find_if(
            dialogs_.pending.begin(), dialogs_.pending.end(),
            [&correlation_id](const PendingDialog& candidate) {
                return candidate.correlation_id == correlation_id;
            });
        if (found == dialogs_.pending.end()) {
            return;
        }
        PendingDialog entry = std::move(*found);
        dialogs_.pending.erase(found);
        if (dialogs_.pending.empty()) {
            drop_dialog_teardown_hook();
        }
        widgets::DialogCloseResult result = incoming;
        if (result.correlation_id.empty()) {
            result.correlation_id = entry.correlation_id;
        }
        entry.handle->deliver(result);
        if (entry.on_close) {
            entry.handle->mark_consumed();
            try {
                entry.on_close(result);
            } catch (const std::exception& error) {
                diagnose("application dialog close callback failed: " +
                         std::string(error.what()));
            } catch (...) {
                diagnose("application dialog close callback failed: "
                         "non-standard exception");
            }
        } else if (entry.promise != nullptr) {
            try {
                entry.promise->set_value(result);
                entry.handle->mark_consumed();
            } catch (const std::future_error&) {
                record_dialog_discard(entry, "future-cancelled");
            }
        } else {
            record_dialog_discard(entry, "unconsumed-handle");
        }
        retire_dialog_host(entry.host_id);
    }

    void ensure_dialog_teardown_hook() {
        if (dialogs_.teardown_hook == 0) {
            dialogs_.teardown_hook = app_.set_step_hook(
                "unmount_tree", [this](Application&) {
                    discard_pending_dialogs();
                });
        }
    }

    void drop_dialog_teardown_hook() {
        if (dialogs_.teardown_hook != 0) {
            (void)app_.remove_step_hook(dialogs_.teardown_hook);
            dialogs_.teardown_hook = 0;
        }
    }

    Error record_dialog_discard(const PendingDialog& entry,
                              const std::string& reason) {
        Error::Options options;
        options.code = "application.dialog.result_discarded";
        options.scope = ErrorScope::Application;
        options.context = {{"application_id", app_.app_id()},
                            {"correlation_id", entry.correlation_id},
                            {"host_id", entry.host_id},
                            {"reason", reason}};
        Error error("application dialog '" + entry.correlation_id +
                       "' result was discarded: " + reason,
                   options);
        if (tree_ != nullptr) {
            try {
                tree_->diagnose(error.serialize());
            } catch (...) {
            }
        }
        return error;
    }

    void retire_pending_slot(const std::string& correlation_id) {
        const auto found = std::find_if(
            dialogs_.pending.begin(), dialogs_.pending.end(),
            [&correlation_id](const PendingDialog& candidate) {
                return candidate.correlation_id == correlation_id;
            });
        if (found != dialogs_.pending.end()) {
            dialogs_.pending.erase(found);
        }
        if (dialogs_.pending.empty()) {
            drop_dialog_teardown_hook();
        }
    }

    void retire_dialog_host(const std::string& host_id) {
        if (tree_ == nullptr) {
            return;
        }
        std::weak_ptr<int> guard = facade_alive_;
        const auto cleanup = [this, guard, host_id] {
            if (guard.expired()) {
                return;
            }
            if (tree_ != nullptr && tree_->find(host_id) != nullptr) {
                (void)tree_->unmount(host_id);
            }
        };
        const bool dispatching = tree_->router() != nullptr &&
                                tree_->router()->dispatch_depth() != 0;
        if (dispatching) {
            if (!tree_->defer_internal(cleanup, host_id + ":remove")) {
                tree_->diagnose("application dialog host '" + host_id +
                                "' could not queue removal");
            }
        } else {
            cleanup();
        }
    }

    void discard_pending_dialogs() {
        for (const PendingDialog& entry : dialogs_.pending) {
            const Error error =
                record_dialog_discard(entry, "application-shutdown");
            if (entry.promise != nullptr) {
                try {
                    entry.promise->set_exception(
                        std::make_exception_ptr(error));
                } catch (const std::future_error&) {
                }
            } else if (!entry.on_close) {
                entry.handle->fail(error);
            }
        }
        dialogs_.pending.clear();
        drop_dialog_teardown_hook();
    }

    void publish_direct(Event event,
                        const tags::TaggableNode* origin = nullptr) {
        router_.dispatch_direct_in_place(event);
        (void)channels_->publish(event, origin);
    }

    void publish_queue_overflow(const QueueOverflowDiagnostic& diagnostic) {
        std::ostringstream message;
        message << "runtime.queue.overflow: lane "
                << static_cast<unsigned>(diagnostic.lane)
                << " collapsed lifecycle intent '"
                << diagnostic.collapsed_intent << "'"
                << " (count " << diagnostic.collapsed_count << ')';
        diagnose(message.str());
        try {
            publish_direct(emitter_.emit(
                "runtime.queue.overflow",
                {{"lane", static_cast<unsigned>(diagnostic.lane)},
                 {"collapsed_intent", diagnostic.collapsed_intent},
                 {"collapsed_count", diagnostic.collapsed_count}},
                std::nullopt, EventPhase::Direct));
        } catch (const std::exception& error) {
            diagnose(std::string("runtime.queue.overflow event delivery ") +
                     "failed: " + error.what());
        } catch (...) {
            diagnose("runtime.queue.overflow event delivery failed: "
                     "non-standard exception");
        }
    }

    Event publish_routed(Event event, const events::Node* target) {
        const auto* origin = dynamic_cast<const tags::TaggableNode*>(target);
        if (target != nullptr) {
            router_.dispatch_in_place(event, *target);
        } else {
            router_.dispatch_direct_in_place(event);
        }
        (void)channels_->publish(event, origin);
        return event;
    }

    Widget* event_origin(const Event& event) const {
        if (!event.target.has_value() || tree_ == nullptr) {
            return nullptr;
        }
        for (Widget* widget : tree_->preorder()) {
            if (widget->address() == *event.target) {
                return widget;
            }
        }
        return nullptr;
    }

    void initialize_registry() {
        if (config_.widget_registry != nullptr) {
            widget_registry_ = config_.widget_registry;
        } else {
            const RegistrationResult result =
                widgets::register_builtin_widgets(owned_widget_registry_);
            if (!result.ok) {
                fail("/runtime/widget_registry", result.diagnostic);
            }
            widget_registry_ = &owned_widget_registry_;
        }
        for (const std::string& name : widget_registry_->names()) {
            const WidgetRegistration* registration =
                widget_registry_->lookup(name);
            if (registration != nullptr) {
                (void)tag_index_.types().register_type(registration->type_name);
            }
        }
    }

    void initialize_persistence() {
        widget_state_policy_ =
            widget_state_policy(plan_, config_);
        persistence_state_ = prepare_runtime_restore(
            plan_, std::nullopt, widget_registry_, widget_state_policy_);
        const bool approval_policy = approval_policy_configured(plan_, config_);
        if (persistence_state_.declarations.empty() && !approval_policy &&
            !agent_repl_profile(plan_) && !widget_state_policy_.enabled) {
            return;
        }
        if (!persistence_enabled(plan_, config_)) {
            if (remembered_approvals_enabled(plan_, config_)) {
                fail("/effective_settings/approvals/remembered",
                     "remembered approvals require persistence");
            }
            return;
        }
        try {
            persistence_store_ = std::make_unique<persistence::SnapshotStore>(
                persistence_storage_config(plan_, config_,
                                           std::string(app_.app_id())));
        } catch (const std::exception& error) {
            fail("/persistence", error.what(), true);
        }
        for (const auto& diagnostic : persistence_store_->diagnostics()) {
            diagnose("persistence storage [" +
                     std::string(persistence::to_string(diagnostic.code)) +
                     "]: " + diagnostic.message);
        }
        const auto loaded = persistence_store_->load();
        for (const auto& diagnostic : loaded.diagnostics) {
            diagnose("persistence load [" +
                     std::string(persistence::to_string(diagnostic.code)) +
                     "]: " + diagnostic.message);
        }
        std::optional<persistence::SnapshotEnvelope> selected_snapshot =
            loaded.snapshot;
        AgentSessionRestore agent_session =
            prepare_agent_session_restore(loaded.snapshot);
        if (loaded.snapshot.has_value()) {
            selected_snapshot->sections.erase("agent-session");
            if (agent_session.section.has_value()) {
                selected_snapshot->sections["agent-session"] =
                    *agent_session.section;
            }
            loaded_persistence_snapshot_ = selected_snapshot;
            remember_snapshot(*selected_snapshot);
            const auto session =
                selected_snapshot->sections.find("agent-session");
            if (session != selected_snapshot->sections.end()) {
                retained_agent_session_fields_ = session->second.fields;
            }
        }
        persistence_state_ = prepare_runtime_restore(
            plan_, selected_snapshot, widget_registry_,
            widget_state_policy_);
        persistence_state_.migration_diagnostics.insert(
            persistence_state_.migration_diagnostics.end(),
            agent_session.migration_diagnostics.begin(),
            agent_session.migration_diagnostics.end());
        for (const auto& diagnostic :
             persistence_state_.migration_diagnostics) {
            diagnose("persistence migration [" +
                     std::string(persistence::to_string(diagnostic.code)) +
                     "] " + diagnostic.message);
        }
        for (const auto& diagnostic : persistence_state_.plan.diagnostics) {
            diagnose("persistence restore [" +
                     std::string(persistence::to_string(diagnostic.code)) +
                     "] " + diagnostic.message);
        }
        diagnose_widget_state(persistence_state_);
        if (persistence_store_->active()) {
            persistence_coalescer_ =
                std::make_unique<persistence::SnapshotSaveCoalescer>(
                    [this](const persistence::SnapshotEnvelope& snapshot) {
                        persistence::WriteResult result =
                            persistence_store_->write(snapshot);
                        if (result.written()) {
                            remember_snapshot(snapshot);
                        }
                        return result;
                    },
                    persistence_write_interval_ms(plan_));
        }
    }

    void initialize_agent_session() {
        if (!agent_repl_profile(plan_)) {
            return;
        }
        const std::uint64_t now = wall_time_ms();
        const auto session = retained_agent_session_fields_.find("session");
        if (session != retained_agent_session_fields_.end() &&
            session->is_object()) {
            const auto timestamp = [](const nlohmann::json& value)
                -> std::optional<std::uint64_t> {
                if (value.is_number_unsigned()) {
                    return value.get<std::uint64_t>();
                }
                if (value.is_number_integer()) {
                    const auto selected = value.get<std::int64_t>();
                    if (selected >= 0) {
                        return static_cast<std::uint64_t>(selected);
                    }
                }
                return std::nullopt;
            };
            const auto identifier = session->find("id");
            const auto created = session->find("created_ms");
            const auto last_active = session->find("last_active_ms");
            const auto created_value =
                created == session->end() ? std::nullopt : timestamp(*created);
            const auto last_active_value = last_active == session->end()
                                               ? std::nullopt
                                               : timestamp(*last_active);
            if (identifier != session->end() && identifier->is_string() &&
                valid_agent_session_id(identifier->get_ref<const std::string&>()) &&
                created_value.has_value() && last_active_value.has_value() &&
                *last_active_value >= *created_value) {
                agent_session_id_ = identifier->get<std::string>();
                agent_session_created_ms_ = *created_value;
                return;
            }
            diagnose("agent-session restore ignored an invalid session identity");
        }
        agent_session_id_ =
            new_agent_session_id(config_.agent_session_id_factory);
        agent_session_created_ms_ = now;
        retained_agent_session_fields_["session"] = {
            {"id", agent_session_id_},
            {"created_ms", now},
            {"last_active_ms", now}};
    }

    nlohmann::json declared_agent_model_settings() const {
        const auto settings = plan_.value.find("effective_settings");
        if (settings == plan_.value.end() || !settings->is_object()) {
            fail("/effective_settings", "must be an object");
        }
        const auto declared = settings->find("agent_model");
        if (declared == settings->end()) {
            return {{"provider", nullptr},
                    {"parameters", nlohmann::json::object()}};
        }
        if (!declared->is_object()) {
            fail("/effective_settings/agent_model", "must be an object");
        }
        for (const auto& [key, value] : declared->items()) {
            (void)value;
            if (key != "provider" && key != "parameters" &&
                key.rfind("x-", 0) != 0) {
                fail("/effective_settings/agent_model/" + key,
                     "is not a recognized field");
            }
        }
        const auto provider = declared->find("provider");
        if (provider == declared->end() || !provider->is_string()) {
            fail("/effective_settings/agent_model/provider",
                 "must be a provider reference");
        }
        const auto parameters = declared->find("parameters");
        const nlohmann::json empty = nlohmann::json::object();
        const nlohmann::json& selected_parameters =
            parameters == declared->end() ? empty : *parameters;
        if (!selected_parameters.is_object() ||
            selected_parameters.size() > 128) {
            fail("/effective_settings/agent_model/parameters",
                 "must be an object with at most 128 fields");
        }
        const std::string reference = provider->get<std::string>();
        constexpr std::string_view prefix = "provider:";
        const auto declarations = plan_.value.find("declarations");
        if (declarations == plan_.value.end() || !declarations->is_object()) {
            fail("/declarations", "must be an object");
        }
        const auto providers = declarations->find("providers");
        if (reference.rfind(prefix, 0) != 0 ||
            providers == declarations->end() || !providers->is_object() ||
            !providers->contains(reference.substr(prefix.size()))) {
            fail("/effective_settings/agent_model/provider",
                 "references an unknown configured provider");
        }
        return {{"provider", reference},
                {"parameters", selected_parameters}};
    }

    nlohmann::json
    normalize_agent_model_settings(const nlohmann::json& value) const {
        if (!value.is_object() || value.size() != 2 ||
            !value.contains("provider") || !value.contains("parameters") ||
            !value.at("parameters").is_object() ||
            value.at("parameters").size() > 128) {
            throw std::invalid_argument(
                "agent model settings have an invalid shape");
        }
        const nlohmann::json& provider = value.at("provider");
        if (provider.is_null()) {
            if (!agent_model_default_.at("provider").is_null() ||
                !value.at("parameters").empty()) {
                throw std::invalid_argument(
                    "agent model settings require a configured provider");
            }
            return {{"provider", nullptr},
                    {"parameters", nlohmann::json::object()}};
        }
        constexpr std::string_view prefix = "provider:";
        const auto declarations = plan_.value.find("declarations");
        if (!provider.is_string() || declarations == plan_.value.end() ||
            !declarations->is_object()) {
            throw std::invalid_argument(
                "agent model settings reference an unknown provider");
        }
        const auto providers = declarations->find("providers");
        if (providers == declarations->end() || !providers->is_object()) {
            throw std::invalid_argument(
                "agent model settings reference an unknown provider");
        }
        const std::string reference = provider.get<std::string>();
        if (reference.rfind(prefix, 0) != 0 ||
            !providers->contains(reference.substr(prefix.size()))) {
            throw std::invalid_argument(
                "agent model settings reference unknown provider '" +
                reference + "'");
        }
        const nlohmann::json& defaults =
            agent_model_default_.at("parameters");
        const nlohmann::json& parameters = value.at("parameters");
        if (!agent_parameter_matches(parameters, defaults)) {
            throw std::invalid_argument(
                "agent model parameters do not match current configuration");
        }
        nlohmann::json merged = defaults;
        for (const auto& [key, member] : parameters.items()) {
            merged[key] = member;
        }
        return {{"provider", reference}, {"parameters", std::move(merged)}};
    }

    void initialize_control_audit() {
        control::AuditLogOptions options;
        if (persistence_store_ != nullptr && persistence_store_->active()) {
            try {
                persistence::AuditStorageConfig audit_config;
                audit_config.app = std::string(app_.app_id());
                audit_config.state_directory =
                    persistence_store_->paths().directory;
                audit_store_ =
                    std::make_unique<persistence::AuditSegmentStore>(
                        std::move(audit_config));
                options.initial_records = audit_store_->records();
                options.record_sink = [this](const auto& records) {
                    audit_store_->append(records);
                };
            } catch (const std::exception& error) {
                audit_store_.reset();
                diagnose(std::string("durable audit unavailable: ") +
                         error.what());
            }
        }
        control_audit_ =
            std::make_unique<control::AuditLog>(std::move(options));
    }

    nlohmann::json audit_inspection() const {
        return {
            {"schema", control::kAuditSchema},
            {"count", control_audit_ != nullptr ? control_audit_->count() : 0},
            {"retained_bytes",
             control_audit_ != nullptr ? control_audit_->retained_bytes() : 0},
            {"durable", audit_store_ != nullptr},
            {"directory",
             audit_store_ != nullptr
                 ? nlohmann::json(audit_store_->directory().u8string())
                 : nlohmann::json(nullptr)},
            {"durable_count",
             audit_store_ != nullptr ? audit_store_->count() : 0},
        };
    }

    std::string application_address() const {
        return "avui://app/" + encode_segment(app_.app_id());
    }

    std::string selected_view_address() const {
        return application_address() + "/view/" +
               encode_segment(selected_view_id_);
    }

    std::string view_widget_prefix(std::string_view view_id) const {
        return application_address() + "/view/" + encode_segment(view_id) +
               "/widget/";
    }

    std::string
    snapshot_address(const persistence::SnapshotEnvelope& snapshot) const {
        return application_address() + "/snapshot/" +
               encode_segment(snapshot.snapshot_id);
    }

    void remember_snapshot(const persistence::SnapshotEnvelope& snapshot,
                           std::string scope = {}) {
        if (scope.empty()) {
            scope = application_address();
        }
        control_snapshots_.erase(
            std::remove_if(
                control_snapshots_.begin(), control_snapshots_.end(),
                [&snapshot](const control::RuntimeSnapshotRecord& record) {
                    return record.identifier == snapshot.snapshot_id;
                }),
            control_snapshots_.end());
        control_snapshots_.push_back(control::RuntimeSnapshotRecord{
            snapshot.snapshot_id, snapshot.created_ms, snapshot.sections.size()});
        while (control_snapshots_.size() > 2) {
            control_snapshots_.erase(control_snapshots_.begin());
        }
        retained_snapshots_.erase(
            std::remove_if(
                retained_snapshots_.begin(), retained_snapshots_.end(),
                [&snapshot](const RetainedSnapshot& retained) {
                    return retained.snapshot.snapshot_id == snapshot.snapshot_id;
                }),
            retained_snapshots_.end());
        retained_snapshots_.push_back(
            RetainedSnapshot{snapshot, std::move(scope)});
        while (retained_snapshots_.size() > 2) {
            retained_snapshots_.erase(retained_snapshots_.begin());
        }
    }

    const persistence::Redactor& persistence_redactor() const {
        if (config_.persistence_redactor) {
            return config_.persistence_redactor;
        }
        static const persistence::Redactor exclude_sensitive =
            [](const persistence::CaptureContext&, const nlohmann::json&) {
                return persistence::RedactionResult::exclude();
            };
        return exclude_sensitive;
    }

    std::set<std::string> selected_view_widget_ids() const {
        std::set<std::string> identifiers;
        if (tree_ != nullptr) {
            std::vector<Widget*> pending = tree_->base_roots();
            while (!pending.empty()) {
                Widget* widget = pending.back();
                pending.pop_back();
                identifiers.insert(std::string(widget->id()));
                for (std::size_t index = 0; index < widget->child_count();
                     ++index) {
                    if (Widget* child = widget->child_widget(index)) {
                        pending.push_back(child);
                    }
                }
            }
        }
        return identifiers;
    }

    widgets::AgentTranscript* agent_transcript() const {
        if (forest_ == nullptr) {
            return nullptr;
        }
        for (const std::string& identifier : forest_->widget_ids()) {
            if (auto* transcript =
                    dynamic_cast<widgets::AgentTranscript*>(
                        forest_->find(identifier))) {
                return transcript;
            }
        }
        return nullptr;
    }

    widgets::AgentComposer* agent_composer() const {
        if (forest_ == nullptr) {
            return nullptr;
        }
        for (const std::string& identifier : forest_->widget_ids()) {
            if (auto* composer = dynamic_cast<widgets::AgentComposer*>(
                    forest_->find(identifier))) {
                return composer;
            }
        }
        return nullptr;
    }

    nlohmann::json agent_profile_fields_for_snapshot() const {
        if (!agent_repl_profile(plan_)) {
            return nlohmann::json::object();
        }
        nlohmann::json fields = nlohmann::json::object();
        if (widgets::AgentTranscript* transcript = agent_transcript()) {
            persistence::PersistenceObject object;
            object.stable_id = "agent-session.transcript";
            object.declarations = {
                PersistenceField{"persist_content", "boolean", false,
                                 Sensitivity::Internal, {}},
                PersistenceField{"meta", "object", nlohmann::json::object(),
                                 Sensitivity::Internal, {}}};
            object.values = {
                {"persist_content", transcript->persist_content()},
                {"meta", transcript->model().persistence_metadata()}};
            if (transcript->persist_content()) {
                object.declarations.push_back(PersistenceField{
                    "content", "array", nlohmann::json::array(),
                    Sensitivity::Sensitive, {}});
                object.values["content"] =
                    transcript->model().persistence_content();
            }
            fields["transcript"] = persistence::capture_declared_fields(
                object, persistence_redactor());
        }

        if (widgets::AgentComposer* composer = agent_composer()) {
            persistence::PersistenceObject object;
            object.stable_id = "agent-session.composer";
            if (composer->persist_history()) {
                object.declarations.push_back(PersistenceField{
                    "history", "array", nlohmann::json::array(),
                    Sensitivity::Sensitive, {}});
                object.values["history"] =
                    composer->capture_persistence_field("history");
            }
            if (composer->persist_draft()) {
                object.declarations.push_back(PersistenceField{
                    "draft", "string", nullptr, Sensitivity::Sensitive, {}});
                object.values["draft"] =
                    composer->capture_persistence_field("draft");
            }
            fields["composer"] = persistence::capture_declared_fields(
                object, persistence_redactor());
        }
        nlohmann::json splits = nlohmann::json::array();
        if (forest_ != nullptr) {
            for (const std::string& identifier : forest_->widget_ids()) {
                if (auto* split = dynamic_cast<widgets::SplitPane*>(
                        forest_->find(identifier))) {
                    splits.push_back(
                        {{"id", identifier}, {"weights", split->weights()}});
                }
            }
        }
        persistence::PersistenceObject profile;
        profile.stable_id = "agent-session.profile";
        profile.declarations.push_back(PersistenceField{
            "layout", "layout-state", nlohmann::json::object(),
            Sensitivity::Internal, {}});
        profile.values["layout"] = {
            {"active_view", selected_view_id_}, {"splits", std::move(splits)}};
        profile.declarations.push_back(PersistenceField{
            "model", "object", nlohmann::json::object(),
            Sensitivity::Internal, {}});
        profile.values["model"] = agent_model_settings_;
        if (widgets::AgentTranscript* transcript = agent_transcript()) {
            profile.declarations.push_back(PersistenceField{
                "viewport", "object", nlohmann::json::object(),
                Sensitivity::Internal, {}});
            profile.values["viewport"] = transcript->viewport_state();
        }
        const nlohmann::json projected = persistence::capture_declared_fields(
            profile, persistence_redactor());
        for (const auto& [key, value] : projected.items()) {
            fields[key] = value;
        }
        return fields;
    }

    void apply_agent_content_persistence() {
        const auto selected =
            retained_agent_session_fields_.find("transcript");
        if (selected != retained_agent_session_fields_.end()) {
            widgets::AgentTranscript* transcript = agent_transcript();
            if (transcript == nullptr) {
                diagnose(
                    "agent-session restore ignored transcript state because "
                    "no agent-transcript widget exists");
            } else {
                const nlohmann::json& raw = *selected;
                const bool valid_shape =
                    raw.is_object() &&
                    (raw.size() == 2 ||
                     (raw.size() == 3 && raw.contains("content"))) &&
                    raw.contains("persist_content") && raw.contains("meta") &&
                    raw.at("persist_content").is_boolean() &&
                    (!raw.contains("content") ||
                     raw.at("persist_content").get<bool>());
                if (!valid_shape) {
                    diagnose("agent-session restore ignored invalid "
                             "transcript fields");
                } else {
                    try {
                        transcript->model().restore_persistence(
                            raw.at("meta"), raw.contains("content")
                                                ? raw.at("content")
                                                : nlohmann::json(nullptr));
                    } catch (const std::exception& error) {
                        diagnose(std::string("agent-session transcript restore "
                                             "ignored: ") +
                                 error.what());
                    }
                }
            }
        }

        const auto composer_state =
            retained_agent_session_fields_.find("composer");
        if (composer_state == retained_agent_session_fields_.end()) {
            return;
        }
        widgets::AgentComposer* composer = agent_composer();
        if (composer == nullptr) {
            diagnose("agent-session restore ignored composer state because no "
                     "agent-composer widget exists");
            return;
        }
        const nlohmann::json& raw = *composer_state;
        const bool history_valid =
            !raw.contains("history") ||
            (raw.at("history").is_array() &&
             std::all_of(raw.at("history").begin(),
                         raw.at("history").end(),
                         [](const nlohmann::json& item) {
                             return item.is_string();
                         }));
        const bool draft_valid =
            !raw.contains("draft") || raw.at("draft").is_null() ||
            raw.at("draft").is_string();
        const bool valid_shape =
            raw.is_object() && raw.size() <= 2 && history_valid &&
            draft_valid &&
            (raw.empty() ||
             (raw.size() == 1 &&
              (raw.contains("history") || raw.contains("draft"))) ||
             (raw.size() == 2 && raw.contains("history") &&
              raw.contains("draft")));
        if (!valid_shape) {
            diagnose("agent-session restore ignored invalid composer fields");
            return;
        }
        nlohmann::json prior = nlohmann::json::object();
        for (const auto& [key, value] : raw.items()) {
            (void)value;
            prior[key] = composer->capture_persistence_field(key);
        }
        std::vector<std::string> attempted;
        try {
            for (const auto& [key, value] : raw.items()) {
                attempted.push_back(key);
                composer->restore_persistence_field(key, value);
            }
        } catch (const std::exception& error) {
            for (auto field = attempted.rbegin(); field != attempted.rend();
                 ++field) {
                try {
                    composer->restore_persistence_field(*field,
                                                        prior.at(*field));
                } catch (const std::exception& rollback_error) {
                    diagnose(std::string("agent-session composer restore "
                                         "rollback failed: ") +
                             rollback_error.what());
                }
            }
            diagnose(std::string("agent-session composer restore ignored: ") +
                     error.what());
        }
    }

    void activate_restored_view(std::string_view view_id) {
        if (view_id == selected_view_id_) {
            return;
        }
        const RuntimeView* view = forest_->find_view(view_id);
        const auto root = mounted_root_ids_.find(std::string(view_id));
        if (view == nullptr || root == mounted_root_ids_.end()) {
            record_agent_session_stale_id(std::string(view_id));
            return;
        }
        Scope& scope = app_.views().lifecycle_scope(view_id);
        (void)tree_->activate_view_root(root->second, scope,
                                        view_widget_prefix(view_id));
        Widget* widget = tree_->find(root->second);
        if (widget == nullptr) {
            throw std::runtime_error("restored View root disappeared");
        }
        pipeline_->set_layout_root(widget, layout_engine_.get());
        selected_view_id_ = std::string(view_id);
        mounted_root_id_ = root->second;
        view_scope_ = &scope;
        control_resolver_->select_view(std::string(view_id));
        (void)app_.views().activate(selected_view_id_,
                                    "agent-session restore");
    }

    void record_agent_session_stale_id(std::string stable_id) {
        auto& plan = persistence_state_.plan;
        const auto existing = std::find_if(
            plan.diagnostics.begin(), plan.diagnostics.end(),
            [&stable_id](const persistence::RestoreDiagnostic& diagnostic) {
                return diagnostic.code ==
                           persistence::RestoreDiagnosticCode::StaleId &&
                       diagnostic.section == "agent-session" &&
                       diagnostic.stable_id == stable_id;
            });
        const std::string message = "stale snapshot id '" + stable_id +
                                    "' in section 'agent-session'";
        if (existing == plan.diagnostics.end()) {
            plan.diagnostics.push_back(
                {persistence::RestoreDiagnosticCode::StaleId,
                 "agent-session", stable_id, "", message});
            if (std::find(plan.stale_ids.begin(), plan.stale_ids.end(),
                          stable_id) == plan.stale_ids.end()) {
                plan.stale_ids.push_back(std::move(stable_id));
                std::sort(plan.stale_ids.begin(), plan.stale_ids.end());
            }
        }
        diagnose(message);
    }

    void apply_agent_layout_persistence() {
        const auto selected = retained_agent_session_fields_.find("layout");
        if (selected == retained_agent_session_fields_.end()) {
            return;
        }
        const nlohmann::json& raw = *selected;
        if (!raw.is_object() || raw.size() != 2 ||
            !raw.contains("active_view") || !raw.contains("splits") ||
            !raw.at("active_view").is_string() ||
            !raw.at("splits").is_array()) {
            diagnose("agent-session restore ignored invalid layout state");
            return;
        }
        struct SplitChange {
            widgets::SplitPane* widget = nullptr;
            std::vector<std::int32_t> prior;
            std::vector<std::int32_t> restored;
        };
        std::vector<SplitChange> changes;
        std::set<std::string> seen;
        for (const nlohmann::json& entry : raw.at("splits")) {
            if (!entry.is_object() || entry.size() != 2 ||
                !entry.contains("id") || !entry.contains("weights") ||
                !entry.at("id").is_string() ||
                !entry.at("weights").is_array()) {
                diagnose("agent-session restore ignored invalid layout state");
                return;
            }
            const std::string identifier = entry.at("id").get<std::string>();
            if (!seen.insert(identifier).second) {
                diagnose("agent-session restore ignored invalid layout state");
                return;
            }
            std::vector<std::int32_t> weights;
            weights.reserve(entry.at("weights").size());
            for (const nlohmann::json& value : entry.at("weights")) {
                std::uint64_t weight = 0;
                if (value.is_number_unsigned()) {
                    weight = value.get<std::uint64_t>();
                } else if (value.is_number_integer()) {
                    const auto signed_weight = value.get<std::int64_t>();
                    if (signed_weight <= 0) {
                        diagnose(
                            "agent-session restore ignored invalid layout state");
                        return;
                    }
                    weight = static_cast<std::uint64_t>(signed_weight);
                } else {
                    diagnose(
                        "agent-session restore ignored invalid layout state");
                    return;
                }
                if (weight == 0 || weight > layout::kMaxSplitWeight) {
                    diagnose(
                        "agent-session restore ignored invalid layout state");
                    return;
                }
                weights.push_back(static_cast<std::int32_t>(weight));
            }
            auto* split = dynamic_cast<widgets::SplitPane*>(
                forest_->find(identifier));
            if (split == nullptr) {
                record_agent_session_stale_id(identifier);
                continue;
            }
            changes.push_back(
                SplitChange{split, split->weights(), std::move(weights)});
        }
        std::size_t attempted = 0;
        const std::string previous_view = selected_view_id_;
        try {
            for (SplitChange& change : changes) {
                ++attempted;
                change.widget->set_weights(change.restored);
            }
            activate_restored_view(
                raw.at("active_view").get_ref<const std::string&>());
        } catch (const std::exception& error) {
            while (attempted > 0) {
                --attempted;
                try {
                    changes[attempted].widget->set_weights(
                        changes[attempted].prior);
                } catch (const std::exception& rollback_error) {
                    diagnose(std::string("agent-session layout rollback "
                                         "failed: ") +
                             rollback_error.what());
                }
            }
            try {
                activate_restored_view(previous_view);
            } catch (const std::exception& rollback_error) {
                diagnose(std::string("agent-session View rollback failed: ") +
                         rollback_error.what());
            }
            diagnose(std::string("agent-session layout restore ignored: ") +
                     error.what());
        }
    }

    void apply_agent_viewport_persistence() {
        const auto selected = retained_agent_session_fields_.find("viewport");
        if (selected == retained_agent_session_fields_.end()) {
            return;
        }
        widgets::AgentTranscript* transcript = agent_transcript();
        if (transcript == nullptr) {
            diagnose("agent-session restore ignored viewport because no "
                     "agent-transcript widget exists");
            return;
        }
        try {
            transcript->restore_viewport_state(*selected);
        } catch (const std::exception& error) {
            diagnose(std::string("agent-session viewport restore ignored: ") +
                     error.what());
        }
    }

    void apply_agent_model_persistence() {
        const auto selected = retained_agent_session_fields_.find("model");
        if (selected == retained_agent_session_fields_.end()) {
            return;
        }
        try {
            agent_model_settings_ = normalize_agent_model_settings(*selected);
        } catch (const std::exception& error) {
            agent_model_settings_ = agent_model_default_;
            diagnose(std::string("agent-session model settings fell back to "
                                 "current defaults: ") +
                     error.what());
        }
    }

    void apply_agent_session_persistence() {
        apply_agent_content_persistence();
        apply_agent_layout_persistence();
        apply_agent_viewport_persistence();
        apply_agent_model_persistence();
    }

    persistence::SnapshotSection capture_persistence_section(
        std::optional<std::string_view> view_scope = std::nullopt) const {
        const std::set<std::string> selected =
            view_scope ? selected_view_widget_ids() : std::set<std::string>{};
        std::map<std::string, persistence::PersistenceObject> grouped;
        for (const auto& resolved : persistence_state_.declarations.fields()) {
            if (view_scope && selected.count(resolved.stable_id) == 0) {
                continue;
            }
            Widget* widget = forest_ != nullptr
                                 ? forest_->find(resolved.stable_id)
                                 : nullptr;
            if (widget == nullptr) {
                continue;
            }
            auto [found, inserted] = grouped.try_emplace(resolved.stable_id);
            if (inserted) {
                found->second.stable_id = resolved.stable_id;
            }
            found->second.declarations.push_back(resolved.declaration);
            found->second.values[resolved.declaration.key] =
                widget->capture_persistence_field(resolved.declaration.key);
        }
        std::vector<persistence::PersistenceObject> objects;
        objects.reserve(grouped.size());
        for (auto& [stable_id, object] : grouped) {
            (void)stable_id;
            objects.push_back(std::move(object));
        }
        return persistence::capture_snapshot_section(
            "avui.widgets/v1", 1, objects, persistence_redactor());
    }

    std::optional<persistence::SnapshotSection> capture_widget_state_section(
        std::optional<std::string_view> view_scope = std::nullopt) {
        // Registration-declared widget state (AVUI-WID-033; ADR-0004 §3).
        if (!widget_state_policy_.enabled || forest_ == nullptr) {
            return std::nullopt;
        }
        const std::set<std::string> selected =
            view_scope ? selected_view_widget_ids() : std::set<std::string>{};
        std::vector<persistence::WidgetStateCaptureObject> entries;
        for (const std::string& stable_id : forest_->widget_ids()) {
            if (view_scope && selected.count(stable_id) == 0) {
                continue;
            }
            const Widget* widget = forest_->find(stable_id);
            if (widget == nullptr) {
                continue;
            }
            const WidgetRegistration* registration =
                widget_registry_->lookup_by_type_name(widget->type_name());
            if (registration == nullptr ||
                registration->persisted_fields.empty()) {
                continue;
            }
            persistence::WidgetStateCaptureObject entry;
            entry.stable_id = stable_id;
            entry.widget_type = registration->name;
            entry.state_version = registration->state_version;
            entry.fields = registration->persisted_fields;
            for (const WidgetPersistedField& field :
                 registration->persisted_fields) {
                if (field.sensitivity == Sensitivity::Secret) {
                    continue;
                }
                try {
                    entry.values[field.key] =
                        widget->capture_persistence_field(field.key);
                } catch (const std::exception& error) {
                    diagnose("widget-state capture excluded field " +
                             stable_id + "." + field.key + ": " +
                             error.what());
                }
            }
            entries.push_back(std::move(entry));
        }
        try {
            persistence::WidgetStateCaptureResult result =
                persistence::capture_widget_state_section(
                    entries, widget_state_policy_.max_state_bytes,
                    persistence_redactor());
            for (const auto& diagnostic : result.diagnostics) {
                diagnose(std::string("widget-state capture [") +
                         persistence::to_string(diagnostic.code) +
                         "]: " + diagnostic.message);
            }
            return result.section;
        } catch (const std::exception& error) {
            diagnose(std::string("widget-state capture failed: ") +
                     error.what());
            return std::nullopt;
        }
    }

    void diagnose_widget_state(const RuntimeRestoreState& state) {
        for (const auto& diagnostic : state.widget_state_diagnostics) {
            diagnose(std::string("persistence widget-state [") +
                     persistence::to_string(diagnostic.code) +
                     "]: " + diagnostic.message);
        }
        if (state.widget_state_outcomes.has_value()) {
            diagnose(
                "persistence widget-state restore outcomes: " +
                std::to_string(state.widget_state_outcomes->applied) +
                " applied, " +
                std::to_string(state.widget_state_outcomes->defaulted) +
                " defaulted, " +
                std::to_string(state.widget_state_outcomes->ignored) +
                " ignored");
        }
    }

    persistence::SnapshotEnvelope
    capture_control_snapshot(std::string_view target) {
        if (persistence_store_ == nullptr || !persistence_store_->active()) {
            throw std::runtime_error("snapshot persistence is unavailable");
        }
        if (target == application_address()) {
            return make_persistence_snapshot(capture_persistence_section());
        }
        if (target == selected_view_address()) {
            return make_persistence_snapshot(
                capture_persistence_section(selected_view_id_));
        }
        throw std::invalid_argument(
            "snapshot target is not the active app or view");
    }

    std::optional<persistence::SnapshotEnvelope>
    resolve_control_snapshot(std::string_view target,
                             std::string_view address) const {
        const auto found = std::find_if(
            retained_snapshots_.begin(), retained_snapshots_.end(),
            [this, target, address](const RetainedSnapshot& retained) {
                return retained.scope == target &&
                       snapshot_address(retained.snapshot) == address;
            });
        return found == retained_snapshots_.end()
                   ? std::nullopt
                   : std::optional<persistence::SnapshotEnvelope>(
                         found->snapshot);
    }

    control::SnapshotRestoreResult restore_control_snapshot(
        std::string_view target, std::string_view address,
        const persistence::SnapshotEnvelope& snapshot) {
        RuntimeRestoreState restored = prepare_runtime_restore(
            plan_, snapshot, widget_registry_, widget_state_policy_);
        const bool view_only = target == selected_view_address();
        if (!view_only && target != application_address()) {
            throw std::invalid_argument(
                "snapshot target is not the active app or view");
        }
        if (restore_generation_ >= static_cast<std::uint64_t>(
                                       std::numeric_limits<std::int64_t>::max())) {
            throw std::overflow_error("snapshot restore generation overflow");
        }
        const std::set<std::string> selected =
            view_only ? selected_view_widget_ids() : std::set<std::string>{};
        std::map<std::string, nlohmann::json> values =
            restored.plan.builder_values;
        for (const auto& [identifier, fields] : restored.plan.mounted_values) {
            nlohmann::json& merged = values[identifier];
            if (!merged.is_object()) {
                merged = nlohmann::json::object();
            }
            for (const auto& [key, value] : fields.items()) {
                merged[key] = value;
            }
        }
        struct RestoreStep {
            Widget* widget = nullptr;
            std::string key;
            nlohmann::json value;
            nlohmann::json prior;
        };
        std::vector<RestoreStep> steps;
        for (const auto& [identifier, fields] : values) {
            if (view_only && selected.count(identifier) == 0) {
                continue;
            }
            Widget* widget =
                forest_ != nullptr ? forest_->find(identifier) : nullptr;
            if (widget == nullptr || !fields.is_object()) {
                continue;
            }
            for (const auto& [key, value] : fields.items()) {
                steps.push_back(
                    RestoreStep{widget, key, value,
                                widget->capture_persistence_field(key)});
            }
        }
        std::size_t attempted = 0;
        std::optional<persistence::SnapshotSection> current;
        try {
            for (RestoreStep& step : steps) {
                ++attempted;
                step.widget->restore_persistence_field(step.key, step.value);
            }
            current = capture_persistence_section();
        } catch (const std::exception& error) {
            std::string diagnostic = error.what();
            while (attempted > 0) {
                --attempted;
                try {
                    RestoreStep& step = steps[attempted];
                    step.widget->restore_persistence_field(step.key, step.prior);
                } catch (const std::exception& rollback_error) {
                    diagnostic += std::string("; rollback failed: ") +
                                  rollback_error.what();
                }
            }
            throw std::runtime_error(diagnostic);
        }
        persistence_state_ = std::move(restored);
        last_persistence_fields_ = current->fields;
        for (const auto& diagnostic :
             persistence_state_.migration_diagnostics) {
            diagnose("persistence migration [" +
                     std::string(persistence::to_string(diagnostic.code)) +
                     "] " + diagnostic.message);
        }
        for (const auto& diagnostic : persistence_state_.plan.diagnostics) {
            diagnose("persistence restore [" +
                     std::string(persistence::to_string(diagnostic.code)) +
                     "] " + diagnostic.message);
        }
        diagnose_widget_state(persistence_state_);
        if (persistence_coalescer_ != nullptr) {
            try {
                persistence_coalescer_->notify(
                    make_persistence_snapshot(*current), persistence_now_ms());
                schedule_persistence_poll();
            } catch (const std::exception& error) {
                diagnose(std::string("persistence save after live restore ") +
                         "failed: " + error.what());
            }
        }
        return control::SnapshotRestoreResult{std::string(address),
                                              ++restore_generation_};
    }

    persistence::SnapshotEnvelope
    make_persistence_snapshot(
        persistence::SnapshotSection section,
        std::optional<persistence::SnapshotSection> widget_state =
            std::nullopt) {
        persistence::SnapshotEnvelope snapshot;
        snapshot.snapshot_id = snapshot_id();
        snapshot.app = std::string(app_.app_id());
        snapshot.created_ms = wall_time_ms();
        snapshot.app_version = application_version(plan_);
        snapshot.sections.emplace("widgets", std::move(section));
        if (!widget_state.has_value()) {
            widget_state = capture_widget_state_section();
        }
        if (widget_state.has_value()) {
            snapshot.sections.emplace("widget-state",
                                      std::move(*widget_state));
        }
        if (remembered_policy_ != nullptr) {
            snapshot.sections.emplace(
                "agent-session",
                remembered_policy_->snapshot_section(
                    agent_session_fields_for_snapshot(snapshot.created_ms)));
        }
        return snapshot;
    }

    nlohmann::json
    agent_session_fields_for_snapshot(std::uint64_t last_active_ms) const {
        nlohmann::json fields = retained_agent_session_fields_;
        const nlohmann::json profile_fields =
            agent_profile_fields_for_snapshot();
        for (const auto& [key, value] : profile_fields.items()) {
            fields[key] = value;
        }
        if (!agent_session_id_.empty()) {
            fields["session"] = {
                {"id", agent_session_id_},
                {"created_ms", agent_session_created_ms_},
                {"last_active_ms",
                 std::max(last_active_ms, agent_session_created_ms_)}};
        }
        return fields;
    }

    bool set_agent_model_settings(std::optional<std::string> provider,
                                  nlohmann::json parameters) {
        if (!agent_repl_profile(plan_)) {
            throw std::runtime_error("agent/REPL profile is not active");
        }
        nlohmann::json selected = normalize_agent_model_settings(
            {{"provider", provider.has_value() ? nlohmann::json(*provider)
                                                : nlohmann::json(nullptr)},
             {"parameters", std::move(parameters)}});
        if (selected == agent_model_settings_) {
            return false;
        }
        agent_model_settings_ = std::move(selected);
        note_persistence_change();
        return true;
    }

    commands::CommandResult start_new_agent_session() {
        if (!agent_repl_profile(plan_)) {
            return commands::CommandResult::failed(
                "agent/REPL profile is not active");
        }
        const std::string previous = agent_session_id_;
        const std::uint64_t now = wall_time_ms();
        agent_session_id_ =
            new_agent_session_id(config_.agent_session_id_factory);
        if (agent_session_id_ == previous) {
            agent_session_id_ = new_agent_session_id();
        }
        agent_session_created_ms_ = now;
        retained_agent_session_fields_["session"] = {
            {"id", agent_session_id_},
            {"created_ms", now},
            {"last_active_ms", now}};

        bool persisted = false;
        if (persistence_coalescer_ != nullptr) {
            try {
                if (persistence_timer_ != 0) {
                    (void)app_.scheduler().cancel(persistence_timer_);
                    persistence_timer_ = 0;
                }
                auto result = persistence_coalescer_->flush_clean_exit(
                    persistence_now_ms(),
                    make_persistence_snapshot(capture_persistence_section()));
                if (result.has_value()) {
                    record_persistence_write(*result);
                    persisted = result->written();
                }
            } catch (const std::exception& error) {
                diagnose(std::string("new agent session persistence failed: ") +
                         error.what());
            }
        }
        return commands::CommandResult::completed(
            {{"session_id", agent_session_id_},
             {"previous_session_id",
              previous.empty() ? nlohmann::json(nullptr)
                               : nlohmann::json(previous)},
             {"persisted", persisted}});
    }

    std::uint64_t persistence_now_ms() {
        const std::int64_t now = app_.clock().now_ms();
        return now < 0 ? 0u : static_cast<std::uint64_t>(now);
    }

    void record_persistence_write(const persistence::WriteResult& result) {
        for (const auto& diagnostic : result.diagnostics) {
            diagnose("persistence write [" +
                     std::string(persistence::to_string(diagnostic.code)) +
                     "]: " + diagnostic.message);
        }
    }

    nlohmann::json persistence_inspection() const {
        nlohmann::json widget_state_outcomes = nlohmann::json(nullptr);
        if (persistence_state_.widget_state_outcomes.has_value()) {
            widget_state_outcomes = {
                {"applied", persistence_state_.widget_state_outcomes->applied},
                {"defaulted",
                 persistence_state_.widget_state_outcomes->defaulted},
                {"ignored", persistence_state_.widget_state_outcomes->ignored}};
        }
        nlohmann::json widget_state_inspection = {
            {"mode", widget_state_policy_.enabled ? std::string("capture")
                                                  : std::string("off")},
            {"max_state_bytes", widget_state_policy_.max_state_bytes},
            {"outcomes", std::move(widget_state_outcomes)}};
        const auto declared = plan_.value.find("persistence");
        const nlohmann::json empty = nlohmann::json::object();
        const nlohmann::json& policy =
            declared != plan_.value.end() && declared->is_object() ? *declared
                                                                   : empty;
        nlohmann::json storage_diagnostics = nlohmann::json::array();
        if (persistence_store_ != nullptr) {
            for (const auto& diagnostic : persistence_store_->diagnostics()) {
                storage_diagnostics.push_back(
                    {{"code", persistence::to_string(diagnostic.code)},
                     {"message", diagnostic.message},
                     {"path", diagnostic.path.has_value()
                                  ? nlohmann::json(
                                        diagnostic.path->lexically_normal()
                                            .u8string())
                                  : nlohmann::json(nullptr)}});
            }
        }
        nlohmann::json migration_diagnostics = nlohmann::json::array();
        for (const auto& diagnostic :
             persistence_state_.migration_diagnostics) {
            migration_diagnostics.push_back(
                {{"code", persistence::to_string(diagnostic.code)},
                 {"section", diagnostic.section},
                 {"schema", diagnostic.schema},
                 {"version", diagnostic.version},
                 {"minimum_supported", diagnostic.minimum_supported},
                 {"current_supported", diagnostic.current_supported},
                 {"message", diagnostic.message}});
        }
        return {
            {"enabled",
             (!persistence_state_.declarations.empty() ||
              approval_policy_configured(plan_, config_) ||
              agent_repl_profile(plan_)) &&
                 persistence_enabled(plan_, config_)},
            {"active", persistence_store_ != nullptr &&
                           persistence_store_->active()},
            {"shared", persistence_store_ != nullptr &&
                           persistence_store_->shared()},
            {"primary_path",
             persistence_store_ != nullptr
                 ? nlohmann::json(persistence_store_->paths()
                                      .primary.lexically_normal()
                                      .u8string())
                 : nlohmann::json(nullptr)},
            {"declaration_count",
             persistence_state_.declarations.fields().size()},
            {"max_size_bytes",
             policy.value("max_size_bytes",
                          persistence::kDefaultMaxSnapshotBytes)},
            {"write_interval_ms", persistence_write_interval_ms(plan_)},
            {"multi_instance",
             policy.value("multi_instance", std::string("disable"))},
            {"pending", persistence_coalescer_ != nullptr &&
                            persistence_coalescer_->pending()},
            {"write_attempts",
             persistence_coalescer_ != nullptr
                 ? persistence_coalescer_->attempts()
                 : 0},
            {"agent_session",
             {{"profile_active", !agent_session_id_.empty()},
              {"id_present", !agent_session_id_.empty()}}},
            {"approvals",
             {{"remembered_enabled",
               remembered_approvals_enabled(plan_, config_)},
              {"remembered_count",
               remembered_policy_ != nullptr
                   ? remembered_policy_->active().size()
                   : 0},
              {"trusted", config_.approval_trusted}}},
            {"restore", persistence_state_.plan.inspect()},
            {"widget_state", std::move(widget_state_inspection)},
            {"migration_diagnostics", std::move(migration_diagnostics)},
            {"storage_diagnostics", std::move(storage_diagnostics)},
        };
    }

    void schedule_persistence_poll() {
        if (persistence_timer_ != 0 || persistence_coalescer_ == nullptr ||
            !persistence_coalescer_->due_ms().has_value()) {
            return;
        }
        const std::uint64_t now = persistence_now_ms();
        const std::uint64_t due = *persistence_coalescer_->due_ms();
        const std::uint64_t remaining = due > now ? due - now : 0;
        if (remaining > static_cast<std::uint64_t>(
                            std::numeric_limits<std::int64_t>::max())) {
            diagnose("persistence save deadline exceeds the scheduler range");
            return;
        }
        persistence_timer_ = app_.scheduler().call_later(
            static_cast<std::int64_t>(remaining),
            [this] {
                persistence_timer_ = 0;
                try {
                    auto result =
                        persistence_coalescer_->poll(persistence_now_ms());
                    if (result.has_value()) {
                        record_persistence_write(*result);
                    }
                    schedule_persistence_poll();
                } catch (const std::exception& error) {
                    diagnose(
                        std::string("persistence scheduled save failed: ") +
                        error.what());
                }
            },
            &app_.root_scope());
    }

    void note_persistence_change() {
        if (!persistence_tracking_ || persistence_coalescer_ == nullptr) {
            return;
        }
        try {
            auto section = capture_persistence_section();
            std::optional<persistence::SnapshotSection> widget_state =
                capture_widget_state_section();
            nlohmann::json widget_state_fields = nlohmann::json::object();
            if (widget_state.has_value()) {
                widget_state_fields = widget_state->fields;
            }
            const nlohmann::json profile_fields =
                agent_profile_fields_for_snapshot();
            if (last_persistence_fields_.has_value() &&
                *last_persistence_fields_ == section.fields &&
                last_widget_state_fields_ == widget_state_fields &&
                last_agent_profile_fields_.has_value() &&
                *last_agent_profile_fields_ == profile_fields) {
                return;
            }
            last_persistence_fields_ = section.fields;
            last_widget_state_fields_ = std::move(widget_state_fields);
            last_agent_profile_fields_ = profile_fields;
            persistence_coalescer_->notify(
                make_persistence_snapshot(std::move(section),
                                          std::move(widget_state)),
                persistence_now_ms());
            schedule_persistence_poll();
        } catch (const std::exception& error) {
            diagnose(std::string("persistence capture failed: ") +
                     error.what());
        }
    }

    void note_approval_policy_change() {
        if (persistence_coalescer_ == nullptr || forest_ == nullptr) {
            return;
        }
        try {
            persistence_coalescer_->notify(
                make_persistence_snapshot(capture_persistence_section()),
                persistence_now_ms());
            schedule_persistence_poll();
        } catch (const std::exception& error) {
            diagnose(std::string("remembered approval persistence failed: ") +
                     error.what());
        }
    }

    void establish_persistence_baseline() {
        if (persistence_coalescer_ == nullptr) {
            return;
        }
        try {
            last_persistence_fields_ = capture_persistence_section().fields;
            if (auto widget_state = capture_widget_state_section();
                widget_state.has_value()) {
                last_widget_state_fields_ = widget_state->fields;
            } else {
                last_widget_state_fields_ = nlohmann::json::object();
            }
            last_agent_profile_fields_ = agent_profile_fields_for_snapshot();
            persistence_tracking_ = true;
        } catch (const std::exception& error) {
            diagnose(std::string("persistence baseline capture failed: ") +
                     error.what());
        }
    }

    void prepare_shutdown_persistence() {
        persistence_tracking_ = false;
        if (persistence_timer_ != 0) {
            (void)app_.scheduler().cancel(persistence_timer_);
            persistence_timer_ = 0;
        }
        if (persistence_coalescer_ == nullptr || forest_ == nullptr) {
            return;
        }
        try {
            shutdown_snapshot_ =
                make_persistence_snapshot(capture_persistence_section());
        } catch (const std::exception& error) {
            shutdown_snapshot_.reset();
            diagnose(std::string("persistence shutdown capture failed: ") +
                     error.what());
        }
    }

    void flush_shutdown_persistence() {
        if (persistence_coalescer_ == nullptr ||
            !shutdown_snapshot_.has_value()) {
            return;
        }
        try {
            auto result = persistence_coalescer_->flush_clean_exit(
                persistence_now_ms(), std::move(shutdown_snapshot_));
            shutdown_snapshot_.reset();
            if (result.has_value()) {
                record_persistence_write(*result);
            }
        } catch (const std::exception& error) {
            diagnose(std::string("persistence clean-exit flush failed: ") +
                     error.what());
        }
    }

    void apply_mounted_persistence() {
        for (const auto& [stable_id, fields] :
             persistence_state_.plan.mounted_values) {
            Widget* widget = forest_->find(stable_id);
            if (widget == nullptr) {
                diagnose("persistence restore ignored unsupported object '" +
                         stable_id + "'");
                continue;
            }
            for (auto field = fields.begin(); field != fields.end(); ++field) {
                try {
                    widget->restore_persistence_field(field.key(),
                                                      field.value());
                } catch (const std::exception& error) {
                    fail("/persistence/fields/" + stable_id + "." + field.key(),
                         error.what());
                }
            }
        }
    }

    void initialize_graph() {
        channels_ = config_.providers.channels != nullptr
                        ? config_.providers.channels
                        : &owned_channels_;
        queue_overflow_observer_ = app_.queue().add_overflow_observer(
            [this](const QueueOverflowDiagnostic& diagnostic) {
                publish_queue_overflow(diagnostic);
            });
        transform_graph_ = instantiate_transform_graph(plan_);

        RuntimeProviderServices provider_services = config_.providers;
        if (provider_services.channels == nullptr) {
            provider_services.channels = channels_;
        }
        if (provider_services.tag_types == nullptr) {
            provider_services.tag_types = &tag_index_.types();
        }
        provider_graph_ = instantiate_provider_graph(
            plan_, app_, std::move(provider_services));
        provider_graph_->manager().set_state_observer(
            [this](const Event& event) { publish_direct(event); });

        model_graph_ = instantiate_model_graph(plan_, app_);
        RuntimeWidgetForest forest = instantiate_widget_forest(
            plan_, *widget_registry_,
            {&model_graph_->registry(),
             &persistence_state_.plan.builder_values});
        forest_ = std::make_unique<RuntimeWidgetForest>(std::move(forest));
        RuntimeView* view = forest_->find_view(selected_view_id_);
        if (view == nullptr) {
            fail("/views", "constructed widget forest omitted selected view '" +
                               selected_view_id_ + "'");
        }
        if (view->roots.size() != 1 || view->roots.front() == nullptr) {
            fail("/views/" + selected_view_id_ + "/roots",
                 "constructed selected view must contain exactly one root");
        }
        for (const RuntimeView& declared_view : forest_->views()) {
            app_.views().add(declared_view.id);
        }
        view_scope_ = &app_.views().lifecycle_scope(selected_view_id_);
        app_.views().add_event_observer(
            [this](const Event& event) { publish_direct(event); });

        binding_graph_ = instantiate_binding_graph(
            plan_, app_, model_graph_->registry(), *forest_,
            &provider_graph_->manager(), transform_graph_->registry());

        render::PipelineConfig pipeline_config;
        pipeline_config.target_fps = target_fps(plan_, config_);
        pipeline_config.min_size = layout::kDefaultMinSize;
        pipeline_config.strict_paint = config_.strict_paint;
        pipeline_ = std::make_unique<render::FramePipeline>(
            backend_, app_.clock(), pipeline_config);

        InitialTheme initial_theme =
            compile_initial_theme(config_, tag_index_.types());
        initial_theme_fingerprint_ = initial_theme.source_fingerprint;
        style_engine_ = std::make_unique<style::StyleEngine>(
            std::move(initial_theme.theme), backend::CapabilityProfile{});
        pipeline_->set_style_engine(style_engine_.get());

        if (config_.theme_path.has_value() && config_.watch_theme) {
            ThemeFileWatcher::Config watcher_config;
            watcher_config.path = *config_.theme_path;
            watcher_config.poll_interval_ms = config_.theme_poll_interval_ms;
            watcher_config.load.source_limits = config_.theme_source_limits;
            watcher_config.load.force_ascii = config_.force_ascii;
            watcher_config.executor = config_.theme_executor;
            watcher_config.apply = [this](style::CompiledTheme theme) {
                // One Lane::Internal callback performs the style swap and
                // frame invalidation as one writer-side transaction.
                style_engine_->apply_theme_change(std::move(theme), nullptr);
                pipeline_->invalidate_all();
            };
            watcher_config.diagnostic = [this](Diagnostic diagnostic) {
                diagnose(format_theme_diagnostic(diagnostic));
            };
            theme_watcher_ = std::make_unique<ThemeFileWatcher>(
                app_.scheduler(), app_.queue(), tag_index_.types(),
                std::move(watcher_config));
        }

        layout::LayoutEngine::Config layout_config;
        layout_config.min_size = std::nullopt;
        layout_engine_ = std::make_unique<layout::LayoutEngine>(layout_config);
        layout_engine_->set_oscillation_sink(
            [this](const layout::OscillationDiagnostic& diagnostic) {
                publish_direct(
                    emitter_.emit("layout.oscillation", diagnostic.to_json()));
            });
        layout_engine_->set_collapse_sink(
            [this](const std::string& id, std::uint64_t geometry_epoch) {
                Widget* widget = tree_ != nullptr ? tree_->find(id) : nullptr;
                publish_direct(
                    emitter_.emit(
                        "widget.collapsed",
                        {{"widget_id", id}, {"geometry_epoch", geometry_epoch}},
                        widget != nullptr
                            ? std::optional<std::string>(widget->address())
                            : std::nullopt,
                        EventPhase::Direct),
                    widget);
            });

        focus_.set_diagnostic_sink(
            [this](std::string message) { diagnose(std::move(message)); });
        focus_.set_delivery(
            [this](const Event& event, const events::Node* node) {
                // Traversal changes pseudo-states without writing widget
                // properties. Dirty both focus endpoints and changed ancestors.
                if (node && (event.type == "focus.in" || event.type == "focus.out" ||
                             event.type == "focus.within")) {
                    if (auto* widget = event_origin(event)) {
                        widget->mark_invalidated(InvalidationClass::Style);
                    }
                }
                Event routed = publish_routed(event, node);
                return !routed.default_prevented;
            });
        router_.set_focus_manager(&focus_);
        router_.set_view_id_provider([this] { return selected_view_id_; });
        router_.set_diagnostic_sink(
            [this](std::string message) { diagnose(std::move(message)); });

        commands_.set_event_sink(
            [this](const Event& event) { publish_direct(event); });

        initialize_control_audit();
        WidgetTree::Config tree_config;
        tree_config.queue = &app_.queue();
        tree_config.widget_workers = &app_.widget_workers();
        tree_config.tag_index = &tag_index_;
        tree_config.style_engine = style_engine_.get();
        tree_config.focus = &focus_;
        tree_config.pipeline = pipeline_.get();
        tree_config.scheduler = &app_.scheduler();
        tree_config.commands = &commands_;
        tree_config.router = &router_;
        if (config_.confirmations == nullptr) {
            owned_confirmations_ =
                std::make_unique<widgets::DialogConfirmationService>();
            tree_config.confirmations = owned_confirmations_.get();
        } else {
            tree_config.confirmations = config_.confirmations;
        }
        confirmations_ = tree_config.confirmations;
        tree_config.text_validators = config_.text_validators;
        tree_config.clipboard = config_.clipboard;
        tree_config.item_renderers = config_.item_renderers;
        tree_config.canvas_renderers = config_.canvas_renderers;
        tree_config.agent_completions = config_.agent_completions;
        tree_config.prompt_templates = config_.prompt_templates;
        tree_config.tool_actions = config_.tool_actions;
        tree_config.diff_review_actions = config_.diff_review_actions;
        tree_config.agent_task_actions = config_.agent_task_actions;
        if (config_.composer_editor_activity) {
            owned_composer_editor_ = std::make_unique<
                widgets::CallbackComposerExternalEditor>([this](std::string_view
                                                                    draft) {
                if (session_ == nullptr) {
                    throw std::logic_error(
                        "composer editor requires an active runtime session");
                }
                std::optional<std::string> edited;
                session_->suspend_for([this, draft, &edited] {
                    edited =
                        config_.composer_editor_activity(std::string(draft));
                });
                return edited;
            });
            tree_config.composer_editor = owned_composer_editor_.get();
        }
        tree_config.transforms = transform_graph_->registry().get();
        tree_config.bindings = &binding_graph_->engine();
        tree_config.providers = &provider_graph_->manager();
        tree_config.exports = &exports_;
        tree_config.operator_audit = control_audit_.get();
        tree_config.diagnostic_sink = [this](std::string message) {
            diagnose(std::move(message));
        };
        tree_config.registry = widget_registry_;
        tree_config.emitter = &emitter_;
        tree_config.widget_event_sink = [this](const Event& event) {
            publish_routed(event, event_origin(event));
        };
        tree_config.state_change_sink = [this] { note_persistence_change(); };
        tree_config.parent_scope = view_scope_;
        tree_config.address_prefix =
            "avui://app/" + encode_segment(app_.app_id()) + "/view/" +
            encode_segment(selected_view_id_) + "/widget/";
        tree_ = std::make_unique<WidgetTree>(std::move(tree_config));
        pipeline_->set_frame_observer([this](const DisplayList&) {
            if (tree_ != nullptr) {
                tree_->note_frame_committed();
            }
        });
        selections_ = std::make_unique<tags::SelectionManager>(
            app_, tag_index_, [](const tags::TaggableNode& node) {
                return static_cast<const Widget&>(node).address();
            });
        control::RememberedPolicyOptions remembered_options;
        remembered_options.trusted = config_.approval_trusted;
        remembered_options.enabled =
            remembered_approvals_enabled(plan_, config_);
        remembered_options.default_ttl_ms =
            remembered_approval_ttl_ms(plan_);
        remembered_options.wall_time_ms = wall_time_ms;
        remembered_options.change_sink =
            [this] { note_approval_policy_change(); };
        remembered_options.diagnostic_sink = [this](std::string message) {
            diagnose(std::move(message));
        };
        remembered_policy_ =
            std::make_unique<control::RememberedPolicyRegistry>(
                std::move(remembered_options));
        if (loaded_persistence_snapshot_.has_value()) {
            const auto session =
                loaded_persistence_snapshot_->sections.find("agent-session");
            if (session != loaded_persistence_snapshot_->sections.end()) {
                remembered_policy_->restore(session->second);
            }
        }
        approvals_ = std::make_unique<control::ApprovalRegistry>(
            "avui://app/" + encode_segment(app_.app_id()), app_.scheduler(),
            emitter_, [this](const Event& event) {
                publish_routed(event, nullptr);
            },
            control::ApprovalRegistryOptions{
                config_.approval_trusted,
                remembered_approvals_enabled(plan_, config_)},
            control_audit_.get(), remembered_policy_.get());
        control_sessions_ = std::make_unique<control::SessionRegistry>(
            "avui://app/" + encode_segment(app_.app_id()), app_.scheduler(),
            emitter_, [this](const Event& event) {
                publish_routed(event, nullptr);
            },
            approvals_.get(), control::SessionRegistry::TokenFactory{},
            control::kMaximumControlSessions, control_audit_.get());
        control::SnapshotControlHooks snapshot_hooks;
        snapshot_hooks.capture = [this](std::string_view target) {
            return capture_control_snapshot(target);
        };
        snapshot_hooks.address =
            [this](const persistence::SnapshotEnvelope& snapshot) {
                return snapshot_address(snapshot);
            };
        snapshot_hooks.remember =
            [this](const persistence::SnapshotEnvelope& snapshot,
                   std::string_view target) {
                remember_snapshot(snapshot, std::string(target));
            };
        snapshot_hooks.resolve = [this](std::string_view target,
                                        std::string_view address) {
            return resolve_control_snapshot(target, address);
        };
        snapshot_hooks.restore =
            [this](std::string_view target, std::string_view address,
                   const persistence::SnapshotEnvelope& snapshot) {
                return restore_control_snapshot(target, address, snapshot);
            };
        snapshot_control_ =
            std::make_unique<control::SnapshotControlService>(
                app_.queue(), persistence_store_.get(),
                std::move(snapshot_hooks));
        control_resolver_ =
            std::make_shared<control::RuntimeControlObjectResolver>(
                app_, *tree_, selected_view_id_,
                control::RuntimeControlObjectSources{
                    &provider_graph_->manager(), &model_graph_->registry(),
                    &binding_graph_->engine(), &commands_, &tag_index_,
                    selections_.get(), approvals_.get(),
                    control_sessions_.get(), &diagnostics_, &control_snapshots_,
                    &exports_, snapshot_control_.get()});
        if (config_.approval_previews != nullptr) {
            approval_previews_ = config_.approval_previews;
        } else {
            owned_approval_previews_ =
                std::make_unique<ControlObjectApprovalPreviewService>(
                    control_resolver_);
            approval_previews_ = owned_approval_previews_.get();
        }
        tree_->attach_approval_services(approvals_.get(), approval_previews_);
        auto capability_policy =
            std::make_shared<control::CapabilityPolicyEngine>(
                control::CapabilityPolicyEngine::Resolver{},
                data::RedactionPolicy{}, remembered_policy_.get(),
                approval_timeout_rules(plan_, config_));
        control_ = std::make_unique<control::ControlDispatcher>(
            app_.queue(), app_.scheduler(), control_resolver_,
            control_sessions_.get(), approvals_.get(), control_audit_.get(),
            std::move(capability_policy));
        if (owned_confirmations_ != nullptr) {
            owned_confirmations_->attach(*tree_);
        }

        InterruptHooks interrupt_hooks;
        interrupt_hooks.status_hint = [this](const std::string& hint) {
            if (config_.interrupt_status_hint) {
                config_.interrupt_status_hint(hint);
            } else {
                diagnose(hint);
            }
        };
        interrupt_hooks.request_confirmation =
            [this](const std::string& prompt,
                   InterruptHooks::ConfirmationResolution resolution) {
                if (confirmations_ == nullptr || mounted_root_id_.empty()) {
                    return false;
                }
                widgets::ConfirmationRequest request;
                request.owner_id = mounted_root_id_;
                request.prompt = prompt;
                request.command = "app.force_quit_confirmation";
                return confirmations_->request(std::move(request),
                                               std::move(resolution));
            };
        interrupt_hooks.request_shutdown = [this](const std::string& reason) {
            return session_ != nullptr &&
                   session_->request_shutdown(reason) != PostResult::Rejected;
        };
        interrupt_hooks.diagnostic = [this](const std::string& message) {
            diagnose(message);
        };
        interrupts_ = std::make_unique<InterruptController>(
            app_, interrupt_policy(plan_, config_), std::move(interrupt_hooks));
        register_application_commands();

        if (agent_repl_profile(plan_)) {
            commands::KeyBinding force_quit;
            force_quit.layer = commands::KeymapLayer::Application;
            force_quit.chord = input::make_chord("\\", {"ctrl"});
            force_quit.command = "app.force_quit_confirmation";
            force_quit.provenance = "avui:agent-repl-default";
            if (!router_.keymap().add_binding(std::move(force_quit))) {
                fail("/runtime/keymap/Ctrl+\\",
                     "could not install the agent force-quit binding");
            }
        }

        app_.add_lifecycle_observer([this](const LifecycleNotification& note) {
            publish_direct(
                emitter_.emit("app.lifecycle.changed",
                              {{"from", to_string(note.from)},
                               {"to", to_string(note.to)},
                               {"reason", note.reason},
                               {"lifecycle_sequence", note.sequence}},
                              "avui://app/" + encode_segment(app_.app_id())));
        });
    }

    void initialize_runtime() {
        RuntimeSessionConfig session_config = config_.session;
        const runtime::PrintAboveFailureSink configured_print_above_failure =
            config_.session.print_above_failure_sink;
        session_config.print_above_failure_sink =
            [this, configured_print_above_failure](
                const avui::Error& failure) {
                diagnose("print-above failure " + failure.code() + ": " +
                         failure.summary());
                if (configured_print_above_failure) {
                    configured_print_above_failure(failure);
                }
            };
        session_ = std::make_unique<RuntimeSession>(app_, backend_, *pipeline_,
                                                    session_config);
        session_->set_event_handler(
            [this](Event& event) { router_.dispatch_input(std::move(event)); });
        session_->set_suspension_hooks(RuntimeSuspensionHooks{
            [this] {
                suspended_focus_.emplace(focus_.suspend_scopes());
                widgets_suspended_ = true;
                tree_->suspend_all_now();
            },
            [this](const backend::CapabilityProfile& profile) {
                style_engine_->set_capabilities(profile);
                backend_.set_title(application_name_);
            },
            [this] {
                std::exception_ptr error;
                if (widgets_suspended_) {
                    widgets_suspended_ = false;
                    try {
                        tree_->resume_all_now();
                    } catch (...) {
                        error = std::current_exception();
                    }
                }
                if (suspended_focus_.has_value()) {
                    try {
                        focus_.restore_scopes(std::move(*suspended_focus_));
                        suspended_focus_.reset();
                    } catch (...) {
                        if (!error) {
                            error = std::current_exception();
                        }
                    }
                }
                if (error) {
                    std::rethrow_exception(error);
                }
            },
        });

        hooks_[0] = app_.set_step_hook("resolve_theme", [this](Application&) {
            style_engine_->set_capabilities(backend_.capabilities());
            backend_.set_title(application_name_);
        });
        hooks_[1] = app_.set_step_hook("mount_tree", [this](Application&) {
            Widget* active_root = nullptr;
            for (RuntimeView& view : forest_->views()) {
                if (view.roots.size() != 1 || view.roots.front() == nullptr) {
                    fail("/views/" + view.id + "/roots",
                         "declared View root is unavailable at mount time");
                }
                const std::string root_id(view.roots.front()->id());
                const bool active = view.id == selected_view_id_;
                Widget& mounted = tree_->mount_view_root(
                    std::move(view.roots.front()),
                    app_.views().lifecycle_scope(view.id),
                    view_widget_prefix(view.id), active);
                mounted_root_ids_.insert_or_assign(view.id, root_id);
                if (active) {
                    mounted_root_id_ = root_id;
                    active_root = &mounted;
                }
            }
            if (active_root == nullptr) {
                fail("/views/" + selected_view_id_,
                     "selected View was not mounted");
            }
            pipeline_->set_layout_root(active_root, layout_engine_.get());
            (void)app_.views().activate(selected_view_id_,
                                        "declarative startup");
            drain_initialization("mount lifecycle");
            apply_mounted_persistence();
            apply_agent_session_persistence();
            drain_initialization("mounted persistence restore");
            establish_persistence_baseline();
        });
        hooks_[2] =
            app_.set_step_hook("init_providers_bindings", [this](Application&) {
                RuntimeCommandServices command_services;
                command_services.commands = &commands_;
                command_services.keymap = &router_.keymap();
                command_services.widgets = forest_.get();
                command_services.tag_types = &tag_index_.types();
                command_services.diagnostic_sink = [this](std::string message) {
                    diagnose(std::move(message));
                };
                command_graph_ = instantiate_command_graph(
                    plan_, std::move(command_services));
                if (config_.activate_providers) {
                    provider_graph_->start();
                }
                drain_initialization("provider and binding initialization");
            });
        hooks_[3] =
            app_.set_step_hook("establish_initial_focus", [this](Application&) {
                const RuntimeView* view = forest_->find_view(selected_view_id_);
                const auto root_id = mounted_root_ids_.find(selected_view_id_);
                Widget* root = root_id == mounted_root_ids_.end()
                                   ? nullptr
                                   : tree_->find(root_id->second);
                if (view == nullptr || root == nullptr) {
                    fail("/views/" + selected_view_id_,
                         "selected view was not mounted before focus setup");
                }
                Widget* default_target = view->focus_entry.has_value()
                                             ? forest_->find(*view->focus_entry)
                                             : nullptr;
                focus::ScopeConfig scope;
                scope.id = selected_view_id_;
                scope.root = root;
                scope.default_target = default_target;
                focus_.push_scope(std::move(scope), "initial-view");
            });
        hooks_[4] =
            app_.set_step_hook("commit_first_frame", [this](Application&) {
                tree_->note_frame_committed();
            });
        hooks_[5] = app_.set_step_hook("cancel_providers_workers",
                                       [this](Application&) {
                                           if (theme_watcher_ != nullptr) {
                                               theme_watcher_->stop();
                                           }
                                           if (provider_graph_ != nullptr) {
                                               provider_graph_->stop();
                                           }
                                           prepare_shutdown_persistence();
                                       });
        hooks_[6] = app_.set_step_hook("unmount_tree", [this](Application&) {
            command_graph_.reset();
            while (focus_.scope_depth() != 0) {
                (void)focus_.pop_scope("application-shutdown");
            }
            if (tree_ != nullptr) {
                tree_->shutdown_unmount_all();
            }
            mounted_root_id_.clear();
            mounted_root_ids_.clear();
            view_focus_.clear();
        });
        hooks_[7] =
            app_.set_step_hook("enter_event_loop", [this](Application&) {
                if (theme_watcher_ != nullptr) {
                    theme_watcher_->start(initial_theme_fingerprint_);
                }
            });
        hooks_[8] =
            app_.set_step_hook("flush_diagnostics", [this](Application&) {
                flush_shutdown_persistence();
            });
    }

    bool target_within_tabs(const commands::CommandContext& context) const {
        const events::Node* target = context.target;
        if (target == nullptr) {
            target = focus_.focused();
        }
        for (const events::Node* current = target; current != nullptr;
             current = current->parent_node()) {
            if (dynamic_cast<const widgets::Tabs*>(current) != nullptr) {
                return true;
            }
        }
        return false;
    }

    bool can_switch_top_level_view(
        const commands::CommandContext& context) const {
        return forest_ != nullptr && forest_->views().size() > 1 &&
               !target_within_tabs(context);
    }

    commands::CommandResult switch_relative_view(int delta) {
        if (forest_ == nullptr || tree_ == nullptr || pipeline_ == nullptr ||
            control_resolver_ == nullptr) {
            return commands::CommandResult::failed(
                "declarative View runtime is unavailable");
        }
        const auto& views = forest_->views();
        const auto current =
            std::find_if(views.begin(), views.end(), [this](const auto& view) {
                return view.id == selected_view_id_;
            });
        if (current == views.end() || views.size() < 2) {
            return commands::CommandResult::failed(
                "presentation scope has fewer than two Views");
        }
        const std::size_t index =
            static_cast<std::size_t>(std::distance(views.begin(), current));
        const std::size_t next_index =
            delta > 0 ? (index + 1) % views.size()
                      : (index + views.size() - 1) % views.size();
        const RuntimeView& next_view = views[next_index];
        const auto next_root_id = mounted_root_ids_.find(next_view.id);
        if (next_root_id == mounted_root_ids_.end()) {
            return commands::CommandResult::failed(
                "target View root is unavailable");
        }

        const std::string previous_id = selected_view_id_;
        view_focus_.insert_or_assign(previous_id, focus_.suspend_scopes());
        try {
            Scope& next_scope = app_.views().lifecycle_scope(next_view.id);
            (void)tree_->activate_view_root(
                next_root_id->second, next_scope,
                view_widget_prefix(next_view.id));
            Widget* next_root = tree_->find(next_root_id->second);
            if (next_root == nullptr) {
                throw std::runtime_error("activated View root disappeared");
            }
            pipeline_->set_layout_root(next_root, layout_engine_.get());
            selected_view_id_ = next_view.id;
            mounted_root_id_ = next_root_id->second;
            view_scope_ = &next_scope;
            control_resolver_->select_view(selected_view_id_);
            (void)app_.views().activate(selected_view_id_,
                                        "semantic view switch");

            const auto saved = view_focus_.find(selected_view_id_);
            if (saved != view_focus_.end()) {
                focus_.restore_scopes(std::move(saved->second));
                view_focus_.erase(saved);
            } else {
                focus::ScopeConfig scope;
                scope.id = selected_view_id_;
                scope.root = next_root;
                scope.default_target = next_view.focus_entry.has_value()
                                           ? forest_->find(*next_view.focus_entry)
                                           : nullptr;
                focus_.push_scope(std::move(scope), "view-switch");
            }
            note_persistence_change();
            return commands::CommandResult::completed(
                {{"view_id", selected_view_id_}});
        } catch (const std::exception& error) {
            try {
                if (focus_.scope_depth() != 0) {
                    view_focus_.insert_or_assign(selected_view_id_,
                                                 focus_.suspend_scopes());
                }
                Scope& previous_scope =
                    app_.views().lifecycle_scope(previous_id);
                const std::string& previous_root_id =
                    mounted_root_ids_.at(previous_id);
                (void)tree_->activate_view_root(
                    previous_root_id, previous_scope,
                    view_widget_prefix(previous_id));
                if (Widget* previous_root = tree_->find(previous_root_id)) {
                    pipeline_->set_layout_root(previous_root,
                                               layout_engine_.get());
                }
                selected_view_id_ = previous_id;
                mounted_root_id_ = previous_root_id;
                view_scope_ = &previous_scope;
                control_resolver_->select_view(previous_id);
                if (app_.views().active_view() != previous_id) {
                    (void)app_.views().activate(previous_id,
                                                "view-switch rollback");
                }
                const auto saved = view_focus_.find(previous_id);
                if (saved != view_focus_.end()) {
                    focus_.restore_scopes(std::move(saved->second));
                    view_focus_.erase(saved);
                }
            } catch (...) {
                diagnose("view switch rollback failed");
            }
            return commands::CommandResult::failed(error.what());
        }
    }

    void register_application_commands() {
        for (const auto& [command, title] :
             std::vector<std::pair<std::string, std::string>>{
                 {"view.next", "Activate next View"},
                 {"view.previous", "Activate previous View"}}) {
            if (!commands_.is_registered(command) &&
                !commands_.register_command(command, title)) {
                fail("/runtime/commands/" + command,
                     "application command registration failed");
            }
        }
        const auto enabled = [this](const commands::CommandContext& context) {
            return can_switch_top_level_view(context);
        };
        const auto disabled = [](const commands::CommandContext&) {
            return "active presentation scope does not contain multiple Views";
        };
        commands_.add_handler(
            "view.next", commands::HandlerTier::Application, "", enabled,
            [this](const commands::CommandContext&) {
                return switch_relative_view(1);
            },
            disabled);
        commands_.add_handler(
            "view.previous", commands::HandlerTier::Application, "", enabled,
            [this](const commands::CommandContext&) {
                return switch_relative_view(-1);
            },
            disabled);

        if (!commands_.register_command("app.interrupt",
                                        "Interrupt foreground work")) {
            fail("/runtime/commands/app.interrupt",
                 "application command registration failed");
        }
        commands_.add_handler(
            "app.interrupt", commands::HandlerTier::Application, "", nullptr,
            [this](const commands::CommandContext&) {
                if (interrupts_ == nullptr) {
                    return commands::CommandResult::failed(
                        "interrupt controller is unavailable");
                }
                const InterruptOutcome outcome = interrupts_->interrupt();
                return commands::CommandResult::completed(
                    {{"outcome", to_string(outcome)}});
            });

        if (!commands_.register_command("app.force_quit_confirmation",
                                        "Confirm force quit")) {
            fail("/runtime/commands/app.force_quit_confirmation",
                 "application command registration failed");
        }
        commands_.add_handler(
            "app.force_quit_confirmation", commands::HandlerTier::Application,
            "", nullptr, [this](const commands::CommandContext&) {
                if (interrupts_ == nullptr) {
                    return commands::CommandResult::failed(
                        "interrupt controller is unavailable");
                }
                const InterruptOutcome outcome =
                    interrupts_->request_force_quit(true);
                return commands::CommandResult::completed(
                    {{"outcome", to_string(outcome)}});
            });

        if (!commands_.register_command("app.quit", "Quit application")) {
            fail("/runtime/commands/app.quit",
                 "application command registration failed");
        }
        commands_.add_handler(
            "app.quit", commands::HandlerTier::Application, "", nullptr,
            [this](const commands::CommandContext&) {
                if (session_ == nullptr) {
                    return commands::CommandResult::failed(
                        "runtime session is unavailable");
                }
                const PostResult posted =
                    session_->request_shutdown("app.quit command");
                if (posted == PostResult::Rejected) {
                    return commands::CommandResult::failed(
                        "shutdown request was rejected");
                }
                return commands::CommandResult::completed();
            });

        // Framework-wide Tab/Shift+Tab focus traversal (AVUI-FOC-003;
        // owner decision 2026-09-28 "implement").
        if (!commands_.register_command("focus.next",
                                        "Focus the next widget")) {
            fail("/runtime/commands/focus.next",
                 "application command registration failed");
        }
        commands_.add_handler(
            "focus.next", commands::HandlerTier::Application, "", nullptr,
            [this](const commands::CommandContext&) {
                return focus_.focus_next("focus.next")
                           ? commands::CommandResult::completed()
                           : commands::CommandResult::failed(
                                 "no focusable peer");
            });
        if (!commands_.register_command("focus.previous",
                                        "Focus the previous widget")) {
            fail("/runtime/commands/focus.previous",
                 "application command registration failed");
        }
        commands_.add_handler(
            "focus.previous", commands::HandlerTier::Application, "",
            nullptr, [this](const commands::CommandContext&) {
                return focus_.focus_previous("focus.previous")
                           ? commands::CommandResult::completed()
                           : commands::CommandResult::failed(
                                 "no focusable peer");
            });

        if (!commands_.register_command("app.suspend", "Suspend application")) {
            fail("/runtime/commands/app.suspend",
                 "application command registration failed");
        }
        commands_.add_handler(
            "app.suspend", commands::HandlerTier::Application, "", nullptr,
            [this](const commands::CommandContext&) {
                if (session_ == nullptr) {
                    return commands::CommandResult::failed(
                        "runtime session is unavailable");
                }
                session_->suspend_for(config_.suspension_activity
                                          ? config_.suspension_activity
                                          : default_suspension_activity);
                return commands::CommandResult::completed();
            });

        if (!commands_.register_command(
                "app.print_above", "Print one line above the live region",
                {commands::ArgField{"text", commands::ArgKind::String, true}})) {
            fail("/runtime/commands/app.print_above",
                 "application command registration failed");
        }
        commands_.add_handler(
            "app.print_above", commands::HandlerTier::Application, "",
            nullptr,
            [this](const commands::CommandContext& context) {
                if (session_ == nullptr) {
                    return commands::CommandResult::failed(
                        "runtime session is unavailable");
                }
                if (!context.args.contains("text") ||
                    !context.args.at("text").is_string()) {
                    return commands::CommandResult::failed(
                        "app.print_above requires a text argument");
                }
                if (!session_->print_above(
                        context.args.at("text").get<std::string>())) {
                    return commands::CommandResult::failed(
                        "app.print_above rejected the line; a structured "
                        "failure was delivered");
                }
                return commands::CommandResult::completed();
            });

        if (!commands_.register_command("app.diagnostics_dump",
                                        "Dump runtime diagnostics")) {
            fail("/runtime/commands/app.diagnostics_dump",
                 "application command registration failed");
        }
        commands_.add_handler(
            "app.diagnostics_dump", commands::HandlerTier::Application, "",
            nullptr, [this](const commands::CommandContext&) {
                return commands::CommandResult::completed(
                    {{"application", app_.app_id()},
                     {"state", to_string(app_.state())},
                     {"view", selected_view_id_},
                     {"mounted_widgets",
                      tree_ != nullptr ? tree_->mounted_count() : 0},
                     {"providers_started",
                      provider_graph_ != nullptr && provider_graph_->started()},
                     {"queue_depth", app_.queue().total_depth()},
                     {"frames_committed",
                      pipeline_ != nullptr ? pipeline_->frames_committed() : 0},
                     {"diagnostic_count", diagnostics_.size()},
                     {"persistence", persistence_inspection()}});
            });

        if (!commands_.register_command("session.new",
                                        "Start a new agent session")) {
            fail("/runtime/commands/session.new",
                 "application command registration failed");
        }
        commands_.add_handler(
            "session.new", commands::HandlerTier::Application, "",
            [this](const commands::CommandContext&) {
                return agent_repl_profile(plan_);
            },
            [this](const commands::CommandContext&) {
                return start_new_agent_session();
            },
            [](const commands::CommandContext&) {
                return "agent/REPL profile is not active";
            });

        // Reversible installed-theme cycling (AVUI-CMD-012): provider-
        // exposed so the operations palette can discover and run them.
        if (!commands_.register_command(
                "app.theme_next", "Switch to the next installed theme", {},
                commands::CommandExposure::provider("app"))) {
            fail("/runtime/commands/app.theme_next",
                 "application command registration failed");
        }
        commands_.add_handler(
            "app.theme_next", commands::HandlerTier::Application, "",
            nullptr, [this](const commands::CommandContext&) {
                return cycle_theme(1);
            });
        if (!commands_.register_command(
                "app.theme_previous", "Switch to the previous installed theme",
                {}, commands::CommandExposure::provider("app"))) {
            fail("/runtime/commands/app.theme_previous",
                 "application command registration failed");
        }
        commands_.add_handler(
            "app.theme_previous", commands::HandlerTier::Application, "",
            nullptr, [this](const commands::CommandContext&) {
                return cycle_theme(-1);
            });
    }

    commands::CommandResult cycle_theme(int delta) {
        if (style_engine_ == nullptr) {
            return commands::CommandResult::failed(
                "style engine is unavailable");
        }
        const std::vector<std::string> names = style::builtin_theme_names();
        const std::string current = style_engine_->theme().name;
        std::size_t selected = 0;
        std::ptrdiff_t index = -1;
        for (std::size_t position = 0; position < names.size(); ++position) {
            if (names[position] == current) {
                index = static_cast<std::ptrdiff_t>(position);
                break;
            }
        }
        if (index < 0) {
            // A non-catalog current theme sits before the catalog: forward
            // enters at the first entry, backward wraps to the last.
            selected = delta > 0 ? 0 : names.size() - 1;
        } else {
            selected = static_cast<std::size_t>(
                (index + delta + static_cast<std::ptrdiff_t>(names.size())) %
                static_cast<std::ptrdiff_t>(names.size()));
        }
        const style::CompiledTheme theme = style::load_builtin_theme(
            names[selected], &tag_index_.types(), config_.force_ascii);
        // Same writer-side swap the theme watcher performs (STY-007).
        style_engine_->apply_theme_change(theme, nullptr);
        pipeline_->invalidate_all();
        return commands::CommandResult::completed(
            {{"theme", names[selected]}});
    }

    void drain_initialization(std::string_view stage) {
        constexpr std::size_t kMaximumMessages = 100000;
        const std::size_t drained = app_.drain(kMaximumMessages);
        if (drained == kMaximumMessages && app_.queue().total_depth() != 0) {
            fail("/runtime/startup",
                 std::string(stage) +
                     " did not quiesce within the initialization bound");
        }
    }

    ConstructionPlan plan_;
    RuntimeHostConfig config_;
    std::string selected_view_id_;
    std::string application_name_;
    backend::Backend& backend_;
    Application app_;
    EventEmitter emitter_;
    events::ChannelHub owned_channels_;
    events::ChannelHub* channels_ = nullptr;
    commands::CommandRegistry commands_;
    focus::FocusManager focus_;
    events::Router router_;
    persistence::ExportService exports_;
    tags::TagIndex tag_index_;
    WidgetRegistry owned_widget_registry_;
    const WidgetRegistry* widget_registry_ = nullptr;
    Scope* view_scope_ = nullptr;

    std::unique_ptr<RuntimeTransformGraph> transform_graph_;
    RuntimeRestoreState persistence_state_;
    std::optional<persistence::SnapshotEnvelope>
        loaded_persistence_snapshot_;
    nlohmann::json retained_agent_session_fields_ = nlohmann::json::object();
    std::string agent_session_id_;
    std::uint64_t agent_session_created_ms_ = 0;
    nlohmann::json agent_model_default_ = nlohmann::json::object();
    nlohmann::json agent_model_settings_ = nlohmann::json::object();
    std::unique_ptr<persistence::SnapshotStore> persistence_store_;
    std::unique_ptr<persistence::SnapshotSaveCoalescer> persistence_coalescer_;
    Scheduler::TimerId persistence_timer_ = 0;
    std::optional<nlohmann::json> last_persistence_fields_;
    nlohmann::json last_widget_state_fields_ = nlohmann::json::object();
    WidgetStateRestorePolicy widget_state_policy_;
    std::optional<nlohmann::json> last_agent_profile_fields_;
    std::optional<persistence::SnapshotEnvelope> shutdown_snapshot_;
    bool persistence_tracking_ = false;
    std::unique_ptr<RuntimeProviderGraph> provider_graph_;
    std::unique_ptr<RuntimeModelGraph> model_graph_;
    std::unique_ptr<RuntimeWidgetForest> forest_;
    std::unique_ptr<RuntimeBindingGraph> binding_graph_;
    std::unique_ptr<render::FramePipeline> pipeline_;
    std::unique_ptr<style::StyleEngine> style_engine_;
    std::unique_ptr<ThemeFileWatcher> theme_watcher_;
    std::uint64_t initial_theme_fingerprint_ = 0;
    std::unique_ptr<layout::LayoutEngine> layout_engine_;
    std::unique_ptr<widgets::DialogConfirmationService> owned_confirmations_;
    widgets::ModalConfirmationService* confirmations_ = nullptr;
    std::unique_ptr<widgets::ComposerExternalEditorService>
        owned_composer_editor_;
    std::unique_ptr<WidgetTree> tree_;
    std::unique_ptr<tags::SelectionManager> selections_;
    std::unique_ptr<persistence::AuditSegmentStore> audit_store_;
    std::unique_ptr<control::AuditLog> control_audit_;
    std::unique_ptr<control::RememberedPolicyRegistry> remembered_policy_;
    std::unique_ptr<control::ApprovalRegistry> approvals_;
    std::unique_ptr<control::SessionRegistry> control_sessions_;
    std::unique_ptr<control::ControlDispatcher> control_;
    std::shared_ptr<control::RuntimeControlObjectResolver> control_resolver_;
    std::unique_ptr<control::SnapshotControlService> snapshot_control_;
    std::unique_ptr<widgets::ApprovalPreviewService> owned_approval_previews_;
    widgets::ApprovalPreviewService* approval_previews_ = nullptr;
    std::unique_ptr<InterruptController> interrupts_;
    std::unique_ptr<RuntimeCommandGraph> command_graph_;
    std::unique_ptr<RuntimeSession> session_;
    std::optional<focus::FocusManager::SuspendedStack> suspended_focus_;
    std::map<std::string, focus::FocusManager::SuspendedStack> view_focus_;
    bool widgets_suspended_ = false;
    std::string mounted_root_id_;
    std::map<std::string, std::string> mounted_root_ids_;
    std::array<Application::StepHookId, 9> hooks_{};
    std::optional<std::thread::id> writer_thread_;
    std::shared_ptr<int> facade_alive_ = std::make_shared<int>(0);
    Queue::OverflowObserverId queue_overflow_observer_ = 0;
    std::vector<std::string> diagnostics_;
    std::vector<control::RuntimeSnapshotRecord> control_snapshots_;
    std::vector<RetainedSnapshot> retained_snapshots_;
    std::uint64_t restore_generation_ = 0;
};

DeclarativeRuntimeHost::DeclarativeRuntimeHost(ConstructionPlan plan,
                                               backend::Backend& backend,
                                               Clock& clock,
                                               RuntimeHostConfig config)
    : impl_(std::make_unique<Impl>(std::move(plan), backend, clock,
                                   std::move(config))) {}

DeclarativeRuntimeHost::~DeclarativeRuntimeHost() = default;

void DeclarativeRuntimeHost::start() {
    impl_->note_writer_thread();
    impl_->session_->start();
}

RuntimeCycle DeclarativeRuntimeHost::run_cycle() {
    impl_->note_writer_thread();
    return impl_->session_->run_cycle();
}

void DeclarativeRuntimeHost::run() {
    impl_->note_writer_thread();
    impl_->session_->run();
}

PostResult DeclarativeRuntimeHost::request_shutdown(std::string reason) {
    return impl_->session_->request_shutdown(std::move(reason));
}

std::future<widgets::NotificationPostResult>
DeclarativeRuntimeHost::notify(std::string message, std::string title,
                               widgets::NotificationSeverity severity,
                               std::optional<std::int64_t> duration_ms) {
    if (impl_->on_writer_thread()) {
        // The center's result (or its typed no-center failure) resolves the
        // caller synchronously on the writer thread.
        widgets::NotificationPostResult result = impl_->post_notification(
            std::move(message), std::move(title), severity, duration_ms);
        std::promise<widgets::NotificationPostResult> promise;
        promise.set_value(std::move(result));
        return promise.get_future();
    }
    auto promise =
        std::make_shared<std::promise<widgets::NotificationPostResult>>();
    std::future<widgets::NotificationPostResult> future =
        promise->get_future();
    const std::weak_ptr<int> guard = impl_->facade_alive_;
    Message posted;
    posted.lane = Lane::Internal;
    posted.fn = [impl = impl_.get(), guard, promise,
                  message = std::move(message), title = std::move(title),
                  severity, duration_ms]() mutable {
        if (guard.expired()) {
            return;
        }
        try {
            promise->set_value(impl->post_notification(
                std::move(message), std::move(title), severity,
                duration_ms));
        } catch (...) {
            promise->set_exception(std::current_exception());
        }
    };
    (void)application().queue().post(std::move(posted));
    return future;
}

std::shared_ptr<widgets::DialogShowHandle>
DeclarativeRuntimeHost::show_dialog(
    std::string title, std::string body,
    std::vector<widgets::DialogAction> actions,
    std::string dismiss_policy, std::string id,
    widgets::Dialog::CloseCallback on_close) {
    impl_->validate_dialog_id("show_dialog", id);
    if (!impl_->on_writer_thread()) {
        throw RuntimeSessionError(
            "avui::DeclarativeRuntimeHost::show_dialog called outside "
            "the UI-writer context");
    }
    return impl_->open_pending_dialog(std::move(title), std::move(body),
                                     std::move(actions),
                                     std::move(dismiss_policy),
                                     std::move(id), on_close, nullptr);
}

std::future<widgets::DialogCloseResult>
DeclarativeRuntimeHost::show_dialog_async(
    std::string title, std::string body,
    std::vector<widgets::DialogAction> actions, std::string dismiss_policy,
    std::string id) {
    impl_->validate_dialog_id("show_dialog_async", id);
    auto promise =
        std::make_shared<std::promise<widgets::DialogCloseResult>>();
    std::future<widgets::DialogCloseResult> future = promise->get_future();
    if (impl_->on_writer_thread()) {
        try {
            (void)impl_->open_pending_dialog(
                std::move(title), std::move(body), std::move(actions),
                std::move(dismiss_policy), std::move(id), nullptr,
                promise);
        } catch (...) {
            try {
                promise->set_exception(std::current_exception());
            } catch (const std::future_error&) {
            }
        }
        return future;
    }
    const std::weak_ptr<int> guard = impl_->facade_alive_;
    Message posted;
    posted.lane = Lane::Internal;
    posted.fn = [impl = impl_.get(), guard, promise,
                  title = std::move(title), body = std::move(body),
                  actions = std::move(actions),
                  dismiss_policy = std::move(dismiss_policy),
                  id = std::move(id)]() mutable {
        if (guard.expired()) {
            return;
        }
        try {
            (void)impl->open_pending_dialog(
                std::move(title), std::move(body), std::move(actions),
                std::move(dismiss_policy), std::move(id), nullptr,
                promise);
        } catch (...) {
            try {
                promise->set_exception(std::current_exception());
            } catch (const std::future_error&) {
            }
        }
    };
    (void)application().queue().post(std::move(posted));
    return future;
}

std::size_t DeclarativeRuntimeHost::pending_dialog_count() const noexcept {
    return impl_->dialogs_.pending.size();
}

std::uint64_t
DeclarativeRuntimeHost::pending_dialog_overflow() const noexcept {
    return impl_->dialogs_.overflow;
}

const std::string& DeclarativeRuntimeHost::selected_view_id() const noexcept {
    return impl_->selected_view_id_;
}

const std::string& DeclarativeRuntimeHost::agent_session_id() const noexcept {
    return impl_->agent_session_id_;
}

const nlohmann::json&
DeclarativeRuntimeHost::agent_model_settings() const noexcept {
    return impl_->agent_model_settings_;
}

bool DeclarativeRuntimeHost::set_agent_model_settings(
    std::optional<std::string> provider, nlohmann::json parameters) {
    return impl_->set_agent_model_settings(std::move(provider),
                                           std::move(parameters));
}

const std::vector<std::string>&
DeclarativeRuntimeHost::diagnostics() const noexcept {
    return impl_->diagnostics_;
}

nlohmann::json DeclarativeRuntimeHost::persistence_inspection() const {
    return impl_->persistence_inspection();
}

nlohmann::json DeclarativeRuntimeHost::audit_inspection() const {
    return impl_->audit_inspection();
}

Application& DeclarativeRuntimeHost::application() noexcept {
    return impl_->app_;
}

const Application& DeclarativeRuntimeHost::application() const noexcept {
    return impl_->app_;
}

RuntimeSession& DeclarativeRuntimeHost::session() noexcept {
    return *impl_->session_;
}

render::FramePipeline& DeclarativeRuntimeHost::pipeline() noexcept {
    return *impl_->pipeline_;
}

style::StyleEngine& DeclarativeRuntimeHost::styles() noexcept {
    return *impl_->style_engine_;
}

WidgetTree& DeclarativeRuntimeHost::tree() noexcept { return *impl_->tree_; }

control::ControlDispatcher& DeclarativeRuntimeHost::control() noexcept {
    return *impl_->control_;
}

control::ApprovalRegistry& DeclarativeRuntimeHost::approvals() noexcept {
    return *impl_->approvals_;
}

control::SessionRegistry&
DeclarativeRuntimeHost::control_sessions() noexcept {
    return *impl_->control_sessions_;
}

control::AuditLog& DeclarativeRuntimeHost::control_audit() noexcept {
    return *impl_->control_audit_;
}

focus::FocusManager& DeclarativeRuntimeHost::focus() noexcept {
    return impl_->focus_;
}

commands::CommandRegistry& DeclarativeRuntimeHost::commands() noexcept {
    return impl_->commands_;
}

tags::SelectionManager& DeclarativeRuntimeHost::selections() noexcept {
    return *impl_->selections_;
}

InterruptController& DeclarativeRuntimeHost::interrupts() noexcept {
    return *impl_->interrupts_;
}

RuntimeWidgetForest& DeclarativeRuntimeHost::widgets() noexcept {
    return *impl_->forest_;
}

RuntimeModelGraph& DeclarativeRuntimeHost::models() noexcept {
    return *impl_->model_graph_;
}

RuntimeProviderGraph& DeclarativeRuntimeHost::providers() noexcept {
    return *impl_->provider_graph_;
}

RuntimeBindingGraph& DeclarativeRuntimeHost::bindings() noexcept {
    return *impl_->binding_graph_;
}

RuntimeTransformGraph& DeclarativeRuntimeHost::transforms() noexcept {
    return *impl_->transform_graph_;
}

} // namespace avui::config
