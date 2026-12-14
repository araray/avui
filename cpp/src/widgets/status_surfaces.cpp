// StatusBar and NotificationCenter implementation — AVUI-WID-007/027.
#include <avui/widgets/status_surfaces.hpp>

#include <algorithm>
#include <cmath>
#include <limits>
#include <map>
#include <set>
#include <sstream>
#include <utility>

#include <avui/data/binding.hpp>
#include <avui/data/manager.hpp>
#include <avui/data/provider.hpp>
#include <avui/events/router.hpp>
#include <avui/tags/tag.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/dialog.hpp>
#include <avui/widgets/spinner_catalog.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {
namespace {

constexpr std::int32_t kMaximumStatusFieldWidth = 4096;
constexpr std::int32_t kPreferredNotificationWidth = 48;
constexpr double kMaximumNotificationDurationSeconds = 3600.0;

std::string bounded_safe_text(std::string_view value, std::size_t maximum,
                              bool single_line = true) {
    std::string out = text::sanitize(value);
    if (single_line) {
        std::replace(out.begin(), out.end(), '\n', ' ');
    }
    if (out.size() <= maximum) {
        return out;
    }
    std::size_t end = 0;
    for (const text::GraphemeCluster& cluster :
         text::grapheme_clusters(out)) {
        const std::size_t next = cluster.byte_offset + cluster.byte_length;
        if (next > maximum) {
            break;
        }
        end = next;
    }
    out.resize(end);
    return out;
}

const char* presentation_name(PresentationState state) noexcept {
    return avui::to_string(state);
}

std::optional<PresentationState>
presentation_from_name(std::string_view value) noexcept {
    if (value == "normal") return PresentationState::Normal;
    if (value == "empty") return PresentationState::Empty;
    if (value == "loading") return PresentationState::Loading;
    if (value == "stale") return PresentationState::Stale;
    if (value == "degraded") return PresentationState::Degraded;
    if (value == "error") return PresentationState::Error;
    if (value == "unavailable") return PresentationState::Unavailable;
    if (value == "permission-denied") {
        return PresentationState::PermissionDenied;
    }
    return std::nullopt;
}

const char* width_name(StatusFieldWidth width) noexcept {
    switch (width) {
    case StatusFieldWidth::Auto: return "auto";
    case StatusFieldWidth::Fixed: return "fixed";
    case StatusFieldWidth::Flex: return "flex";
    }
    return "auto";
}

std::string severity_marker(NotificationSeverity severity) {
    switch (severity) {
    case NotificationSeverity::Info: return "i";
    case NotificationSeverity::Success: return "+";
    case NotificationSeverity::Warning: return "!";
    case NotificationSeverity::Error: return "x";
    case NotificationSeverity::Critical: return "!!";
    }
    return "i";
}

std::string aligned(std::string value, std::int32_t width,
                    std::string_view alignment) {
    value = ellipsize(value, width, layout::EllipsisPlacement::End);
    const std::int32_t used = static_cast<std::int32_t>(text::text_width(value));
    const std::int32_t gap = std::max<std::int32_t>(0, width - used);
    if (alignment == "right") {
        return std::string(static_cast<std::size_t>(gap), ' ') + value;
    }
    if (alignment == "center") {
        const std::int32_t left = gap / 2;
        return std::string(static_cast<std::size_t>(left), ' ') + value +
               std::string(static_cast<std::size_t>(gap - left), ' ');
    }
    return value + std::string(static_cast<std::size_t>(gap), ' ');
}

WidgetConfig card_config(std::string id, std::string severity_style) {
    WidgetConfig config;
    config.id = std::move(id);
    config.type_name = "Notification";
    config.style_role = "notification";
    config.focusable = false;
    config.activation_command.clear();
    config.tags.push_back(
        {tags::Tag::parse(severity_style), tags::Provenance::Code});
    return config;
}

WidgetConfig layer_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    config.type_name = "NotificationLayer";
    config.style_role = "notification-layer";
    config.focusable = false;
    config.activation_command.clear();
    return config;
}

} // namespace

// -------------------------------------------------------------------------
// StatusBar
// -------------------------------------------------------------------------

StatusBar::StatusBar(WidgetConfig config)
    : Widget(status_config(std::move(config))),
      fields_(&properties(), "fields", [] {
          PropertyDeclaration<nlohmann::json> declaration;
          declaration.initial = nlohmann::json::array();
          declaration.invalidation = InvalidationClass::Measure;
          declaration.normalize = [](const nlohmann::json& value) {
              return normalize_fields(value);
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      animated_loading_(&properties(), "animated_loading", [] {
          PropertyDeclaration<bool> declaration;
          declaration.initial = false;
          declaration.invalidation = InvalidationClass::Paint;
          declaration.config_eligible = true;
          return declaration;
      }()),
      spinner_(&properties(), "spinner", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.initial = kDefaultSpinnerName;
          declaration.normalize = [](const std::string& value) {
              return normalize_spinner(value);
          };
          declaration.invalidation = InvalidationClass::Paint;
          declaration.config_eligible = true;
          return declaration;
      }()) {
    fields_.add_observer([this](const nlohmann::json&,
                                const nlohmann::json& value) {
        specs_ = parse_fields(value);
        update_loading_timer();
    });
    animated_loading_.add_observer([this](const bool&, const bool&) {
        sync_loading_timer();
    });
}

StatusBar::~StatusBar() {
    alive_.reset();
    detach_runtime_services();
}

WidgetConfig StatusBar::status_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        config.type_name = "StatusBar";
    }
    if (config.style_role.empty()) {
        config.style_role = "status";
    }
    config.focusable = false;
    config.activation_command.clear();
    return config;
}

nlohmann::json StatusBar::normalize_fields(const nlohmann::json& value) {
    if (!value.is_array()) {
        throw PropertyError("status-bar.fields: expected an array");
    }
    if (value.size() > kMaxStatusFields) {
        throw PropertyError("status-bar.fields: at most " +
                            std::to_string(kMaxStatusFields) +
                            " fields are allowed");
    }
    nlohmann::json normalized = nlohmann::json::array();
    std::set<std::string> ids;
    const std::set<std::string> allowed = {
        "align", "detail", "id", "state", "text", "width"};
    for (std::size_t index = 0; index < value.size(); ++index) {
        const nlohmann::json& item = value[index];
        if (!item.is_object()) {
            throw PropertyError("status-bar.fields[" +
                                std::to_string(index) +
                                "]: expected an object");
        }
        for (auto member = item.begin(); member != item.end(); ++member) {
            if (allowed.count(member.key()) == 0) {
                throw PropertyError("status-bar.fields[" +
                                    std::to_string(index) +
                                    "]: unknown member '" + member.key() +
                                    "'");
            }
        }
        if (!item.contains("id") || !item.at("id").is_string()) {
            throw PropertyError("status-bar.fields[" +
                                std::to_string(index) +
                                "].id: expected a string");
        }
        const std::string id = bounded_safe_text(
            item.at("id").get<std::string>(), 128);
        if (id.empty() || !ids.insert(id).second) {
            throw PropertyError("status-bar.fields[" +
                                std::to_string(index) +
                                "].id: expected a unique non-empty ID");
        }
        const auto string_member = [&](std::string_view name,
                                       std::string fallback) {
            const auto found = item.find(std::string(name));
            if (found == item.end()) {
                return fallback;
            }
            if (!found->is_string()) {
                throw PropertyError("status-bar.fields[" +
                                    std::to_string(index) + "]." +
                                    std::string(name) +
                                    ": expected a string");
            }
            return found->get<std::string>();
        };
        const std::string align = string_member("align", "left");
        if (align != "left" && align != "center" && align != "right") {
            throw PropertyError("status-bar.fields[" +
                                std::to_string(index) +
                                "].align: expected left, center, or right");
        }
        const std::string state = string_member("state", "normal");
        if (!presentation_from_name(state).has_value()) {
            throw PropertyError("status-bar.fields[" +
                                std::to_string(index) +
                                "].state: unknown presentation state");
        }
        nlohmann::json width = item.value("width", nlohmann::json("auto"));
        if (width.is_string()) {
            const std::string policy = width.get<std::string>();
            if (policy != "auto" && policy != "flex") {
                throw PropertyError("status-bar.fields[" +
                                    std::to_string(index) +
                                    "].width: expected auto, flex, or a "
                                    "positive integer");
            }
        } else if (width.is_number_integer()) {
            const std::int64_t cells = width.get<std::int64_t>();
            if (cells < 1 || cells > kMaximumStatusFieldWidth) {
                throw PropertyError("status-bar.fields[" +
                                    std::to_string(index) +
                                    "].width: fixed width is outside [1, " +
                                    std::to_string(kMaximumStatusFieldWidth) +
                                    "]");
            }
        } else {
            throw PropertyError("status-bar.fields[" +
                                std::to_string(index) +
                                "].width: expected auto, flex, or a positive "
                                "integer");
        }
        normalized.push_back(
            {{"id", id},
             {"text", bounded_safe_text(string_member("text", ""),
                                        kMaxStatusTextBytes)},
             {"align", align},
             {"width", std::move(width)},
             {"state", state},
             {"detail", bounded_safe_text(string_member("detail", ""),
                                          kMaxStatusTextBytes)}});
    }
    return normalized;
}

std::vector<StatusField>
StatusBar::parse_fields(const nlohmann::json& value) {
    std::vector<StatusField> result;
    result.reserve(value.size());
    for (const nlohmann::json& item : value) {
        StatusField field;
        field.id = item.at("id").get<std::string>();
        field.text = item.at("text").get<std::string>();
        field.align = item.at("align").get<std::string>();
        const nlohmann::json& width = item.at("width");
        if (width.is_number_integer()) {
            field.width_policy = StatusFieldWidth::Fixed;
            field.width = width.get<std::int32_t>();
        } else if (width.get<std::string>() == "flex") {
            field.width_policy = StatusFieldWidth::Flex;
        }
        field.state = *presentation_from_name(
            item.at("state").get<std::string>());
        field.detail = item.at("detail").get<std::string>();
        result.push_back(std::move(field));
    }
    return result;
}

std::string StatusBar::field_text(const StatusField& field) {
    switch (field.state) {
    case PresentationState::Normal: return field.text;
    case PresentationState::Empty: return kEmptyPlaceholder;
    case PresentationState::Loading: return kLoadingPlaceholder;
    case PresentationState::Stale:
        return std::string(kStaleMarker) +
               (field.text.empty() ? "" : " " + field.text);
    case PresentationState::Degraded:
        return std::string(kDegradedMarker) +
               (field.text.empty() ? "" : " " + field.text) +
               (field.detail.empty() ? "" : " " + field.detail);
    case PresentationState::Error:
        return std::string(kErrorMarker) +
               (field.detail.empty()
                    ? (field.text.empty() ? "" : " " + field.text)
                    : " " + field.detail);
    case PresentationState::Unavailable: return kUnavailableMarker;
    case PresentationState::PermissionDenied: return kDeniedMarker;
    }
    return field.text;
}

std::string StatusBar::normalize_spinner(const std::string& value) {
    if (value.empty()) {
        throw PropertyError("status-bar.spinner: expected a spinner name");
    }
    if (default_spinner_registry().lookup(value) == nullptr) {
        throw PropertyError("status-bar.spinner: no registered spinner "
                            "named '" +
                            value + "'");
    }
    return value;
}

const char* StatusBar::field_frame(const StatusField& field) const {
    if (!animated_loading_.get() ||
        field.state != PresentationState::Loading) {
        return nullptr;
    }
    const SpinnerSpec* spec = default_spinner_registry().lookup(spinner_.get());
    if (spec == nullptr) {
        return nullptr;
    }
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    if (scheduler != nullptr && scheduler->reduced_motion()) {
        return spec->frames[0].c_str();
    }
    const std::string* frame =
        default_spinner_registry().frame_at(spinner_.get(), loading_phase_);
    return frame != nullptr ? frame->c_str() : nullptr;
}

void StatusBar::sync_loading_timer() {
    loading_phase_ = 0;
    update_loading_timer();
}

void StatusBar::update_loading_timer() {
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    const bool want =
        mounted() && !loading_suspended_ && animated_loading_.get() &&
        std::any_of(specs_.begin(), specs_.end(), [](const StatusField& f) {
            return f.state == PresentationState::Loading;
        }) &&
        scheduler != nullptr && !scheduler->reduced_motion() &&
        default_spinner_registry().lookup(spinner_.get()) != nullptr;
    if (want && loading_timer_ == 0) {
        loading_scheduler_ = scheduler;
        std::weak_ptr<int> guard = alive_;
        loading_timer_ = scheduler->call_every(
            kSpinnerTickMs,
            [this, guard] {
                if (!guard.expired()) {
                    loading_tick();
                }
            },
            widget_scope());
    } else if (!want && loading_timer_ != 0) {
        cancel_loading_timer();
    }
}

void StatusBar::cancel_loading_timer() {
    if (loading_timer_ != 0 && loading_scheduler_ != nullptr) {
        loading_scheduler_->cancel(loading_timer_);
    }
    loading_timer_ = 0;
    loading_scheduler_ = nullptr;
}

void StatusBar::loading_tick() {
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    if (!mounted() || scheduler == nullptr) {
        return;
    }
    const SpinnerSpec* spec = default_spinner_registry().lookup(spinner_.get());
    if (scheduler->reduced_motion() || spec == nullptr) {
        // Self-heal: stop ticking and repaint the static markers.
        update_loading_timer();
        mark_content_paint_invalidated();
        return;
    }
    const std::int64_t cycle = static_cast<std::int64_t>(spec->frames.size()) *
                              spec->interval_frames;
    loading_phase_ = (loading_phase_ + 1) % cycle;
    mark_content_paint_invalidated();
}

bool StatusBar::set_field_text(std::string_view id, std::string text_value) {
    nlohmann::json next = fields_.get();
    for (nlohmann::json& field : next) {
        if (field.at("id").get_ref<const std::string&>() == id) {
            field["text"] = std::move(text_value);
            fields_.set(std::move(next));
            return true;
        }
    }
    return false;
}

bool StatusBar::set_field_presentation(std::string_view id,
                                       PresentationState state,
                                       std::string detail) {
    nlohmann::json next = fields_.get();
    for (nlohmann::json& field : next) {
        if (field.at("id").get_ref<const std::string&>() == id) {
            field["state"] = presentation_name(state);
            field["detail"] = std::move(detail);
            fields_.set(std::move(next));
            return true;
        }
    }
    return false;
}

std::vector<std::int32_t>
StatusBar::resolved_widths(std::int32_t available) const {
    std::vector<std::int32_t> widths(specs_.size(), 0);
    if (available <= 0 || specs_.empty()) {
        return widths;
    }
    const std::int32_t gaps = static_cast<std::int32_t>(specs_.size() - 1);
    const std::int32_t content_budget = std::max(0, available - gaps);
    std::vector<std::size_t> flex;
    std::int64_t used = 0;
    for (std::size_t index = 0; index < specs_.size(); ++index) {
        const StatusField& field = specs_[index];
        if (field.width_policy == StatusFieldWidth::Fixed) {
            widths[index] = field.width;
        } else if (field.width_policy == StatusFieldWidth::Flex) {
            widths[index] = 1;
            flex.push_back(index);
        } else {
            widths[index] = std::max<std::int32_t>(
                1, std::min<std::int32_t>(
                       kMaximumStatusFieldWidth,
                       static_cast<std::int32_t>(
                           text::text_width(field_text(field)))));
        }
        used += widths[index];
    }
    if (used < content_budget && !flex.empty()) {
        std::int32_t remaining =
            content_budget - static_cast<std::int32_t>(used);
        const std::int32_t share =
            remaining / static_cast<std::int32_t>(flex.size());
        std::int32_t extra = remaining % static_cast<std::int32_t>(flex.size());
        for (const std::size_t index : flex) {
            widths[index] += share + (extra-- > 0 ? 1 : 0);
        }
    } else if (used > content_budget) {
        std::int64_t deficit = used - content_budget;
        const auto shrink = [&](StatusFieldWidth kind) {
            for (std::size_t index = widths.size(); index-- > 0 && deficit > 0;) {
                if (specs_[index].width_policy != kind) {
                    continue;
                }
                const std::int32_t take = static_cast<std::int32_t>(
                    std::min<std::int64_t>(widths[index], deficit));
                widths[index] -= take;
                deficit -= take;
            }
        };
        shrink(StatusFieldWidth::Flex);
        shrink(StatusFieldWidth::Auto);
        shrink(StatusFieldWidth::Fixed);
    }
    return widths;
}

Size StatusBar::on_measure(layout::LayoutContext&, Size available) {
    if (available.height <= 0 || specs_.empty()) {
        return Size{0, 0};
    }
    const std::vector<std::int32_t> widths =
        resolved_widths(available.width);
    std::int64_t total = specs_.empty() ? 0 : specs_.size() - 1;
    for (const std::int32_t width : widths) {
        total += width;
    }
    return Size{std::min<std::int32_t>(
                    available.width,
                    static_cast<std::int32_t>(std::min<std::int64_t>(
                        total, std::numeric_limits<std::int32_t>::max()))),
                1};
}

void StatusBar::on_paint(Painter& painter) const {
    const Rect content = content_rect();
    if (content.empty() || specs_.empty()) {
        return;
    }
    painter.fill(Rect{content.origin, {content.size.width, 1}},
                 resolved_style());
    const std::vector<std::int32_t> widths =
        resolved_widths(content.size.width);
    std::int32_t x = content.origin.x;
    for (std::size_t index = 0; index < specs_.size(); ++index) {
        if (widths[index] <= 0 || x >= content.right()) {
            continue;
        }
        const StatusField& field = specs_[index];
        const std::int32_t width =
            std::min(widths[index], content.right() - x);
        const std::string part =
            field.state == PresentationState::Normal
                ? "field"
                : std::string("field-") + presentation_name(field.state);
        std::string text = field_text(field);
        const char* frame = field_frame(field);
        if (frame != nullptr) {
            // OBS-023: the spinner frame precedes the field text; the
            // static widths above stay animation-free by design.
            text = std::string(frame) + " " +
                   (field.text.empty() ? std::string(kLoadingPlaceholder)
                                       : field.text);
        }
        painter.write_text(Point{x, content.origin.y},
                           aligned(std::move(text), width, field.align),
                           resolved_part_style(part));
        x += width;
        if (index + 1 < specs_.size() && x < content.right()) {
            painter.write_text(Point{x++, content.origin.y}, " ",
                               resolved_part_style("separator"));
        }
    }
}

std::vector<std::string> StatusBar::style_parts() const {
    return {"field",          "field-empty",       "field-loading",
            "field-stale",    "field-degraded",    "field-error",
            "field-unavailable", "field-permission-denied", "separator"};
}

commands::CommandResult StatusBar::refresh_bound_providers() {
    if (mounted_tree_ == nullptr || mounted_tree_->binding_engine() == nullptr ||
        mounted_tree_->provider_manager() == nullptr) {
        return commands::CommandResult::failed(
            "status bar has no binding/provider services");
    }
    const std::vector<std::string> ids =
        mounted_tree_->binding_engine()->provider_ids_bound_to_widget(id());
    std::size_t accepted = 0;
    std::size_t skipped = 0;
    std::size_t failed = 0;
    nlohmann::json providers = nlohmann::json::array();
    for (const std::string& provider_id : ids) {
        data::ProviderRefreshResult result;
        try {
            result = mounted_tree_->provider_manager()->request_refresh(
                provider_id);
        } catch (const std::exception& error) {
            result = data::ProviderRefreshResult::failed(error.what());
        } catch (...) {
            result = data::ProviderRefreshResult::failed(
                "unknown provider refresh exception");
        }
        std::string status;
        switch (result.status) {
        case data::ProviderRefreshStatus::Accepted:
            status = "accepted";
            ++accepted;
            break;
        case data::ProviderRefreshStatus::Skipped:
            status = "skipped";
            ++skipped;
            break;
        case data::ProviderRefreshStatus::Failed:
            status = "failed";
            ++failed;
            break;
        }
        providers.push_back({{"id", provider_id},
                             {"status", status},
                             {"message", result.message}});
    }
    if (ids.empty()) {
        skipped = 1;
    }
    nlohmann::json value = {{"accepted", accepted},
                            {"skipped", skipped},
                            {"failed", failed},
                            {"providers", std::move(providers)}};
    return failed == 0 ? commands::CommandResult::completed(std::move(value))
                       : commands::CommandResult::failed(
                             "one or more status providers failed to refresh");
}

void StatusBar::register_commands() {
    if (commands_ == nullptr) {
        return;
    }
    if (!commands_->is_registered("status.refresh")) {
        commands_->register_command("status.refresh", "Refresh status");
    }
    std::weak_ptr<int> guard = alive_;
    command_handlers_.push_back(commands_->add_handler(
        "status.refresh", commands::HandlerTier::WidgetLocal,
        std::string(id()), nullptr,
        [this, guard](const commands::CommandContext&) {
            return guard.expired()
                       ? commands::CommandResult::failed(
                             "status bar was destroyed")
                       : refresh_bound_providers();
        }));
}

void StatusBar::detach_runtime_services() {
    if (commands_ != nullptr) {
        for (const std::uint64_t handler : command_handlers_) {
            commands_->remove_handler(handler);
        }
    }
    command_handlers_.clear();
    commands_ = nullptr;
    mounted_tree_ = nullptr;
}

void StatusBar::on_mount() {
    mounted_tree_ = tree();
    commands_ = tree() != nullptr ? tree()->command_registry() : nullptr;
    register_commands();
    update_loading_timer();
}

void StatusBar::on_unmount() {
    detach_runtime_services();
    cancel_loading_timer();
}

void StatusBar::on_suspend() {
    loading_suspended_ = true;
    update_loading_timer();
}

void StatusBar::on_resume() {
    loading_suspended_ = false;
    update_loading_timer();
}

void StatusBar::on_reduced_motion_changed(bool) { update_loading_timer(); }

nlohmann::json StatusBar::inspect() const {
    nlohmann::json out = Widget::inspect();
    nlohmann::json fields = nlohmann::json::array();
    for (const StatusField& field : specs_) {
        fields.push_back({{"id", field.id},
                          {"text", field.text},
                          {"display", field_text(field)},
                          {"align", field.align},
                          {"width_policy", width_name(field.width_policy)},
                          {"width", field.width},
                          {"presentation_state",
                           presentation_name(field.state)},
                          {"detail", field.detail}});
    }
    out["status_bar"] = {{"field_count", specs_.size()},
                         {"fields", fields}};
    nlohmann::json accessibility_fields = nlohmann::json::array();
    for (std::size_t index = 0; index < specs_.size(); ++index) {
        nlohmann::json record = fields[index];
        const StatusField& field = specs_[index];
        const PresentationState state = field.state;
        // Semantic projection of field presentation states (AVUI-A11Y-007):
        // error is exposed as invalid and loading as busy so the states never
        // rely on color alone.
        if (state == PresentationState::Error) {
            record["error"] = true;
        }
        if (state == PresentationState::Loading) {
            record["busy"] = true;
            // OBS-023: announce "loading" plus the field text — never the
            // frame glyph; "display" stays the static text.
            record["announced"] =
                "loading" +
                (field.text.empty() ? std::string()
                                     : " " + field.text);
        }
        accessibility_fields.push_back(std::move(record));
    }
    out["accessibility"] = {{"role", "status"},
                            {"fields", std::move(accessibility_fields)}};
    return out;
}

// -------------------------------------------------------------------------
// NotificationCenter internal overlay widgets
// -------------------------------------------------------------------------

class NotificationCard final : public Widget {
  public:
    NotificationCard(NotificationCenter& owner, std::string widget_id,
                     std::string notification_id, std::string message,
                     NotificationSeverity severity, bool assertive,
                     std::string severity_style, bool actionable,
                     std::string title = "")
        : Widget(card_config(std::move(widget_id),
                             std::move(severity_style))),
          owner_(owner), notification_id_(std::move(notification_id)),
          message_(std::move(message)), severity_(severity),
          assertive_(assertive), actionable_(actionable),
          title_(std::move(title)) {}

    ~NotificationCard() override {
        alive_.reset();
        detach();
    }

    const std::string& notification_id() const { return notification_id_; }
    std::int32_t preferred_width() const {
        const std::string value = display_text();
        return static_cast<std::int32_t>(text::text_width(value));
    }

    std::vector<std::string> style_parts() const override {
        return {"marker", "message"};
    }

    Size on_measure(layout::LayoutContext&, Size available) override {
        return Size{std::min(available.width, preferred_width()),
                    available.height > 0 ? 1 : 0};
    }

    void on_paint(Painter& painter) const override {
        const Rect content = content_rect();
        if (content.empty()) {
            return;
        }
        painter.fill(content, resolved_style());
        const std::string prefix = text_prefix();
        if (!prefix.empty()) {
            painter.write_text(content.origin, prefix,
                               resolved_part_style("marker"));
        }
        const std::int32_t prefix_width =
            static_cast<std::int32_t>(text::text_width(prefix));
        painter.write_text(
            Point{content.origin.x + prefix_width, content.origin.y},
            ellipsize(message_,
                      std::max<std::int32_t>(0,
                                             content.size.width - prefix_width),
                      layout::EllipsisPlacement::End),
            resolved_part_style("message"));
    }

    void on_mount() override {
        router_ = tree() != nullptr ? tree()->router() : nullptr;
        if (router_ == nullptr || !actionable_) {
            return;
        }
        std::weak_ptr<int> guard = alive_;
        handler_ = router_->add_handler(
            *this, "input.mouse.released",
            [this, guard](events::EventContext& context) {
                if (guard.expired() ||
                    context.event().payload.value("button", "") != "left") {
                    return;
                }
                owner_.acknowledge(notification_id_, "pointer");
                context.mark_handled();
            });
    }

    void on_unmount() override { detach(); }

    nlohmann::json inspect() const override {
        nlohmann::json out = Widget::inspect();
        out["notification"] = {
            {"id", notification_id_.empty()
                       ? nlohmann::json(nullptr)
                       : nlohmann::json(notification_id_)},
            {"message", message_},
            {"severity", to_string(severity_)},
            {"title", title_.empty() ? nlohmann::json(nullptr)
                                     : nlohmann::json(title_)},
            {"actionable", actionable_},
        };
        out["accessibility"] = {
            {"role", assertive_ ? "alert" : "status"},
            {"live", assertive_ ? "assertive" : "polite"},
            {"message", message_},
        };
        return out;
    }

  private:
    std::string text_prefix() const {
        std::string prefix = notification_id_.empty()
                                 ? std::string()
                                 : severity_marker(severity_) + " ";
        if (!title_.empty()) {
            prefix += title_ + ": ";
        }
        return prefix;
    }

    std::string display_text() const { return text_prefix() + message_; }

    void detach() {
        if (router_ != nullptr && handler_ != 0) {
            router_->remove_handler(handler_);
        }
        handler_ = 0;
        router_ = nullptr;
    }

    NotificationCenter& owner_;
    std::string notification_id_;
    std::string message_;
    NotificationSeverity severity_;
    bool assertive_ = false;
    bool actionable_ = true;
    std::string title_;
    events::Router* router_ = nullptr;
    std::uint64_t handler_ = 0;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

class NotificationLayer final : public Widget {
  public:
    NotificationLayer(NotificationCenter& owner, std::string id)
        : Widget(layer_config(std::move(id))), owner_(owner) {}

    events::PointerPolicy pointer_policy() const override {
        return events::PointerPolicy::ChildrenOnly;
    }

    Size on_measure(layout::LayoutContext&, Size available) override {
        return available;
    }

    void on_arrange(layout::LayoutContext& context, Rect content) override {
        owner_.arrange_layer(*this, context, content);
    }

    nlohmann::json inspect() const override {
        nlohmann::json out = Widget::inspect();
        out["notification_layer"] = {
            {"pointer_policy", "children-only"},
            {"modal", false},
            {"focus_scope", false},
        };
        return out;
    }

  private:
    NotificationCenter& owner_;
};

// -------------------------------------------------------------------------
// NotificationCenter
// -------------------------------------------------------------------------

const char* to_string(NotificationSeverity severity) noexcept {
    switch (severity) {
    case NotificationSeverity::Info: return "info";
    case NotificationSeverity::Success: return "success";
    case NotificationSeverity::Warning: return "warning";
    case NotificationSeverity::Error: return "error";
    case NotificationSeverity::Critical: return "critical";
    }
    return "info";
}

std::optional<NotificationSeverity>
notification_severity_from_string(std::string_view value) noexcept {
    if (value == "info") return NotificationSeverity::Info;
    if (value == "success") return NotificationSeverity::Success;
    if (value == "warning") return NotificationSeverity::Warning;
    if (value == "error") return NotificationSeverity::Error;
    if (value == "critical") return NotificationSeverity::Critical;
    return std::nullopt;
}

const char* to_string(NotificationPostStatus status) noexcept {
    switch (status) {
    case NotificationPostStatus::Visible: return "visible";
    case NotificationPostStatus::Overflowed: return "overflowed";
    case NotificationPostStatus::Muted: return "muted";
    case NotificationPostStatus::RequiresDialog: return "requires-dialog";
    case NotificationPostStatus::Unavailable: return "unavailable";
    }
    return "unavailable";
}

NotificationCenter::NotificationCenter(WidgetConfig config)
    : Widget(center_config(std::move(config))),
      max_visible_(&properties(), "max_visible", [] {
          PropertyDeclaration<std::int64_t> declaration;
          declaration.initial = 3;
          declaration.invalidation = InvalidationClass::Arrange;
          declaration.normalize = [](const std::int64_t& value) {
              if (value < 1 ||
                  value > static_cast<std::int64_t>(
                              kMaxNotificationsVisible)) {
                  throw PropertyError(
                      "notification-center.max_visible: expected a value in "
                      "[1, " +
                      std::to_string(kMaxNotificationsVisible) + "]");
              }
              return value;
          };
          declaration.serializable = true;
          declaration.config_eligible = true;
          return declaration;
      }()),
      duration_(&properties(), "duration", [] {
          PropertyDeclaration<double> declaration;
          declaration.initial = 5.0;
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.normalize = [](const double& value) {
              if (!std::isfinite(value) || value < 0.0 ||
                  value > kMaximumNotificationDurationSeconds) {
                  throw PropertyError(
                      "notification-center.duration: expected finite seconds "
                      "in [0, 3600]");
              }
              return value;
          };
          declaration.serializable = true;
          declaration.config_eligible = true;
          return declaration;
      }()),
      severity_styles_(&properties(), "severity_styles", [] {
          PropertyDeclaration<nlohmann::json> declaration;
          declaration.initial = default_severity_styles();
          declaration.invalidation = InvalidationClass::Style;
          declaration.normalize = [](const nlohmann::json& value) {
              return normalize_severity_styles(value);
          };
          declaration.serializable = true;
          declaration.config_eligible = true;
          return declaration;
      }()),
      position_(&properties(), "position", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.initial = "top-right";
          declaration.invalidation = InvalidationClass::Arrange;
          declaration.normalize = [](const std::string& value) {
              if (value != "top-left" && value != "top-right" &&
                  value != "bottom-left" && value != "bottom-right") {
                  throw PropertyError(
                      "notification-center.position: expected top-left, "
                      "top-right, bottom-left, or bottom-right");
              }
              return value;
          };
          declaration.serializable = true;
          declaration.config_eligible = true;
          return declaration;
      }()),
      muted_severities_(&properties(), "muted_severities", [] {
          PropertyDeclaration<nlohmann::json> declaration;
          declaration.initial = nlohmann::json::array();
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.normalize = [](const nlohmann::json& value) {
              return normalize_muted_severities(value);
          };
          declaration.serializable = true;
          declaration.config_eligible = true;
          return declaration;
      }()) {
    set_visibility(Visibility::HIDDEN);
    declare_persistence_field(
        {"max_visible", "integer", 3, Sensitivity::Public,
         "state-version-1 notification display policy"});
    declare_persistence_field(
        {"duration", "number", 5.0, Sensitivity::Public,
         "state-version-1 notification display policy"});
    declare_persistence_field(
        {"severity_styles", "object", default_severity_styles(),
         Sensitivity::Public, "state-version-1 notification display policy"});
    declare_persistence_field(
        {"position", "string", "top-right", Sensitivity::Public,
         "state-version-1 notification display policy"});
    declare_persistence_field(
        {"muted_severities", "array", nlohmann::json::array(),
         Sensitivity::Public, "state-version-1 notification display policy"});

    max_visible_.add_observer(
        [this](const std::int64_t&, const std::int64_t&) {
            reconcile_capacity();
            schedule_visual_rebuild();
        });
    duration_.add_observer([this](const double&, const double&) {
        reschedule_expiry();
    });
    severity_styles_.add_observer(
        [this](const nlohmann::json&, const nlohmann::json&) {
            schedule_visual_rebuild();
        });
    position_.add_observer([this](const std::string&, const std::string&) {
        schedule_visual_rebuild();
    });
    muted_severities_.add_observer(
        [this](const nlohmann::json&, const nlohmann::json&) {
            reconcile_muting();
            schedule_visual_rebuild();
        });
}

NotificationCenter::~NotificationCenter() {
    alive_.reset();
    cancel_all_expiry();
    detach_runtime_services();
}

WidgetConfig NotificationCenter::center_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        config.type_name = "NotificationCenter";
    }
    if (config.style_role.empty()) {
        config.style_role = "notification-center";
    }
    config.focusable = false;
    config.activation_command.clear();
    return config;
}

nlohmann::json NotificationCenter::default_severity_styles() {
    return {{"info", "notification-info"},
            {"success", "notification-success"},
            {"warning", "notification-warning"},
            {"error", "notification-error"},
            {"critical", "notification-critical"}};
}

nlohmann::json NotificationCenter::normalize_severity_styles(
    const nlohmann::json& value) {
    if (!value.is_object()) {
        throw PropertyError(
            "notification-center.severity_styles: expected an object");
    }
    nlohmann::json result = default_severity_styles();
    for (auto member = value.begin(); member != value.end(); ++member) {
        if (!notification_severity_from_string(member.key()).has_value()) {
            throw PropertyError(
                "notification-center.severity_styles: unknown severity '" +
                member.key() + "'");
        }
        if (!member.value().is_string() ||
            member.value().get_ref<const std::string&>().empty()) {
            throw PropertyError(
                "notification-center.severity_styles." + member.key() +
                ": expected a non-empty style tag");
        }
        const std::string tag = member.value().get<std::string>();
        try {
            (void)tags::Tag::parse(tag);
        } catch (const std::exception& error) {
            throw PropertyError(
                "notification-center.severity_styles." + member.key() +
                ": " + error.what());
        }
        result[member.key()] = tag;
    }
    return result;
}

nlohmann::json NotificationCenter::normalize_muted_severities(
    const nlohmann::json& value) {
    if (!value.is_array()) {
        throw PropertyError(
            "notification-center.muted_severities: expected an array");
    }
    nlohmann::json result = nlohmann::json::array();
    std::set<std::string> seen;
    for (const nlohmann::json& item : value) {
        if (!item.is_string() ||
            !notification_severity_from_string(
                 item.get_ref<const std::string&>())
                 .has_value()) {
            throw PropertyError(
                "notification-center.muted_severities: unknown severity");
        }
        const std::string severity = item.get<std::string>();
        if (seen.insert(severity).second) {
            result.push_back(severity);
        }
    }
    return result;
}

std::string NotificationCenter::safe_message(std::string_view value) {
    return bounded_safe_text(value, kMaxNotificationMessageBytes);
}

bool NotificationCenter::muted(NotificationSeverity severity) const {
    const std::string name = to_string(severity);
    return std::find(muted_severities_.get().begin(),
                     muted_severities_.get().end(), name) !=
           muted_severities_.get().end();
}

std::string
NotificationCenter::severity_style(NotificationSeverity severity) const {
    return severity_styles_.get().at(to_string(severity)).get<std::string>();
}

void NotificationCenter::append_history(const Record& record) {
    if (history_.size() == kMaxNotificationHistory) {
        history_.pop_front();
        ++history_evicted_;
    }
    history_.push_back(record);
    if (history_open_) {
        if (auto* dialog = dynamic_cast<Dialog*>(
                mounted_tree_ != nullptr
                    ? mounted_tree_->find(history_dialog_id())
                    : nullptr)) {
            dialog->set_body(history_text());
        }
    }
}

void NotificationCenter::update_history(std::string_view notification_id,
                                        std::string status,
                                        std::string reason,
                                        std::int64_t ended_ms) {
    for (Record& record : history_) {
        if (record.id == notification_id) {
            record.status = std::move(status);
            record.reason = std::move(reason);
            record.ended_ms = ended_ms;
            break;
        }
    }
    if (history_open_ && mounted_tree_ != nullptr) {
        if (auto* dialog = dynamic_cast<Dialog*>(
                mounted_tree_->find(history_dialog_id()))) {
            dialog->set_body(history_text());
        }
    }
}

void NotificationCenter::emit_posted(const Record& record,
                                     NotificationPostStatus status) {
    emit_event("notification.posted",
               {{"id", record.id},
                {"severity", to_string(record.severity)},
                {"message", record.message},
                {"assertive", record.assertive},
                {"disposition", to_string(status)}});
}

void NotificationCenter::emit_ended(const Record& record,
                                    std::string_view event,
                                    std::string_view reason) {
    emit_event(std::string(event),
               {{"id", record.id},
                {"severity", to_string(record.severity)},
                {"reason", std::string(reason)}});
}

void NotificationCenter::schedule_expiry(Active& entry) {
    cancel_expiry(entry);
    std::int64_t delay = 0;
    if (entry.record.duration_ms.has_value()) {
        if (*entry.record.duration_ms <= 0 || scheduler_ == nullptr) {
            return;
        }
        delay = std::max<std::int64_t>(1, *entry.record.duration_ms);
    } else {
        const double millis = duration_.get() * 1000.0;
        if (duration_.get() <= 0.0 || scheduler_ == nullptr) {
            return;
        }
        delay = static_cast<std::int64_t>(
            std::max(1.0, std::min(millis,
                                   static_cast<double>(
                                       std::numeric_limits<
                                           std::int64_t>::max()))));
    }
    const std::string notification_id = entry.record.id;
    std::weak_ptr<int> guard = alive_;
    entry.timer = scheduler_->call_later(
        delay,
        [this, guard, notification_id] {
            if (!guard.expired()) {
                expire(notification_id);
            }
        },
        widget_scope());
}

void NotificationCenter::cancel_expiry(Active& entry) {
    if (entry.timer != 0 && scheduler_ != nullptr) {
        scheduler_->cancel(entry.timer);
    }
    entry.timer = 0;
}

void NotificationCenter::cancel_all_expiry() {
    for (Active& entry : active_) {
        cancel_expiry(entry);
    }
}

NotificationPostResult NotificationCenter::post(NotificationRequest request) {
    const bool needs_timer =
        (request.duration_ms.has_value() && *request.duration_ms > 0) ||
        (!request.duration_ms.has_value() && duration_.get() > 0.0);
    if (!mounted() || mounted_tree_ == nullptr ||
        (needs_timer && scheduler_ == nullptr)) {
        ++delivery_rejections_;
        return {NotificationPostStatus::Unavailable, {},
                "notification center is not attached to a timed runtime"};
    }
    request.message = safe_message(request.message);
    request.title = bounded_safe_text(request.title, kMaxNotificationTitleBytes);
    if (request.message.empty()) {
        ++delivery_rejections_;
        return {NotificationPostStatus::Unavailable, {},
                "notification message is empty"};
    }
    if (request.requires_decision) {
        ++decision_rejections_;
        diagnose("notification-center '" + std::string(id()) +
                 "' rejected a decision-bearing notification; use Dialog");
        return {NotificationPostStatus::RequiresDialog, {},
                "decision-bearing notifications require an explicit dialog"};
    }
    Record record;
    record.id = "n" + std::to_string(++next_id_);
    record.message = std::move(request.message);
    record.severity = request.severity;
    record.assertive = request.assertive;
    record.posted_ms = scheduler_ != nullptr ? scheduler_->now_ms() : 0;
    record.title = std::move(request.title);
    record.duration_ms = request.duration_ms;

    if (muted(record.severity)) {
        record.status = "muted";
        record.reason = "policy";
        ++muted_count_;
        append_history(record);
        emit_posted(record, NotificationPostStatus::Muted);
        return {NotificationPostStatus::Muted, record.id,
                "notification recorded but muted by policy"};
    }
    if (active_.size() >= static_cast<std::size_t>(max_visible_.get())) {
        ++overflow_count_;
        record.status = "overflowed";
        record.reason = "max-visible";
        if (!schedule_visual_rebuild()) {
            --overflow_count_;
            ++delivery_rejections_;
            return {NotificationPostStatus::Unavailable, {},
                    "runtime queue rejected notification presentation"};
        }
        append_history(record);
        emit_posted(record, NotificationPostStatus::Overflowed);
        return {NotificationPostStatus::Overflowed, record.id,
                "notification summarized by the overflow indicator"};
    }

    record.status = "visible";
    active_.push_back(Active{record, 0});
    schedule_expiry(active_.back());
    if (!schedule_visual_rebuild()) {
        cancel_expiry(active_.back());
        active_.pop_back();
        ++delivery_rejections_;
        return {NotificationPostStatus::Unavailable, {},
                "runtime queue rejected notification presentation"};
    }
    append_history(record);
    emit_posted(record, NotificationPostStatus::Visible);
    return {NotificationPostStatus::Visible, record.id,
            "notification is visible"};
}

void NotificationCenter::expire(std::string notification_id) {
    const auto found = std::find_if(
        active_.begin(), active_.end(), [&notification_id](const Active& entry) {
            return entry.record.id == notification_id;
        });
    if (found == active_.end()) {
        return;
    }
    Record record = found->record;
    found->timer = 0;
    active_.erase(found);
    const std::int64_t now = scheduler_ != nullptr ? scheduler_->now_ms() : 0;
    update_history(record.id, "expired", "duration", now);
    emit_ended(record, "notification.expired", "duration");
    hide_stale_visuals();
    schedule_visual_rebuild();
}

bool NotificationCenter::acknowledge(std::string_view notification_id,
                                     std::string reason) {
    const auto found = std::find_if(
        active_.begin(), active_.end(), [notification_id](const Active& entry) {
            return entry.record.id == notification_id;
        });
    if (found == active_.end()) {
        return false;
    }
    Record record = found->record;
    cancel_expiry(*found);
    active_.erase(found);
    const std::int64_t now = scheduler_ != nullptr ? scheduler_->now_ms() : 0;
    update_history(record.id, "acknowledged", reason, now);
    emit_ended(record, "notification.acknowledged", reason);
    hide_stale_visuals();
    schedule_visual_rebuild();
    return true;
}

bool NotificationCenter::dismiss(
    std::optional<std::string> notification_id, std::string reason) {
    if (!notification_id.has_value()) {
        if (active_.empty()) {
            return false;
        }
        notification_id = active_.back().record.id;
    }
    return acknowledge(*notification_id, std::move(reason));
}

std::size_t NotificationCenter::dismiss_all(std::string reason) {
    std::vector<std::string> ids;
    ids.reserve(active_.size());
    for (const Active& entry : active_) {
        ids.push_back(entry.record.id);
    }
    std::size_t dismissed = 0;
    for (const std::string& notification_id : ids) {
        dismissed += acknowledge(notification_id, reason) ? 1U : 0U;
    }
    overflow_count_ = 0;
    hide_stale_visuals();
    schedule_visual_rebuild();
    return dismissed;
}

void NotificationCenter::reconcile_capacity() {
    while (active_.size() > static_cast<std::size_t>(max_visible_.get())) {
        Active entry = std::move(active_.back());
        active_.pop_back();
        cancel_expiry(entry);
        ++overflow_count_;
        update_history(entry.record.id, "overflowed", "max-visible-changed",
                       scheduler_ != nullptr ? scheduler_->now_ms() : 0);
    }
    hide_stale_visuals();
}

void NotificationCenter::reconcile_muting() {
    for (auto entry = active_.begin(); entry != active_.end();) {
        if (!muted(entry->record.severity)) {
            ++entry;
            continue;
        }
        Record record = entry->record;
        cancel_expiry(*entry);
        entry = active_.erase(entry);
        ++muted_count_;
        const std::int64_t now =
            scheduler_ != nullptr ? scheduler_->now_ms() : 0;
        update_history(record.id, "acknowledged", "muted-policy", now);
        emit_ended(record, "notification.acknowledged", "muted-policy");
    }
    hide_stale_visuals();
}

void NotificationCenter::reschedule_expiry() {
    for (Active& entry : active_) {
        schedule_expiry(entry);
    }
}

std::string NotificationCenter::overlay_root_id() const {
    return std::string(id()) + "/__notification_overlay";
}

std::string NotificationCenter::history_dialog_id() const {
    return std::string(id()) + "/__notification_history";
}

bool NotificationCenter::schedule_visual_rebuild() {
    if (mounted_tree_ == nullptr || rebuild_pending_) {
        return mounted_tree_ != nullptr;
    }
    rebuild_pending_ = true;
    std::weak_ptr<int> guard = alive_;
    const bool queued = mounted_tree_->defer_internal(
        [this, guard] {
            if (!guard.expired()) {
                rebuild_pending_ = false;
                rebuild_visual_now();
            }
        },
        overlay_root_id() + ":rebuild");
    if (!queued) {
        rebuild_pending_ = false;
        diagnose("notification-center '" + std::string(id()) +
                 "' could not queue an overlay rebuild");
    }
    return queued;
}

void NotificationCenter::hide_stale_visuals() {
    std::set<std::string> active_ids_set;
    for (const Active& entry : active_) {
        active_ids_set.insert(entry.record.id);
    }
    for (NotificationCard* card : cards_) {
        if (card != nullptr &&
            (card->notification_id().empty() ||
             active_ids_set.count(card->notification_id()) == 0)) {
            card->set_visibility(Visibility::HIDDEN);
        }
    }
    if (layer_ != nullptr && active_.empty() && overflow_count_ == 0) {
        layer_->set_visibility(Visibility::HIDDEN);
    }
}

void NotificationCenter::rebuild_visual_now() {
    if (mounted_tree_ == nullptr || !mounted()) {
        return;
    }
    if (layer_ != nullptr &&
        mounted_tree_->find(overlay_root_id()) != layer_) {
        layer_ = nullptr;
        cards_.clear();
    }
    if (active_.empty() && overflow_count_ == 0) {
        if (layer_ != nullptr) {
            const std::string root_id = overlay_root_id();
            layer_ = nullptr;
            cards_.clear();
            (void)mounted_tree_->unmount(root_id);
        }
        return;
    }
    if (layer_ == nullptr) {
        auto layer =
            std::make_unique<NotificationLayer>(*this, overlay_root_id());
        layer_ = layer.get();
        mounted_tree_->mount_owned_overlay_root(*this, std::move(layer));
    }
    std::vector<std::string> old_ids;
    old_ids.reserve(cards_.size());
    for (NotificationCard* card : cards_) {
        if (card != nullptr) {
            old_ids.push_back(std::string(card->id()));
        }
    }
    cards_.clear();
    for (const std::string& card_id : old_ids) {
        if (mounted_tree_->find(card_id) != nullptr) {
            (void)mounted_tree_->unmount(card_id);
        }
    }
    for (const Active& entry : active_) {
        const std::string card_id = overlay_root_id() + "/" + entry.record.id;
        auto card = std::make_unique<NotificationCard>(
            *this, card_id, entry.record.id, entry.record.message,
            entry.record.severity, entry.record.assertive,
            severity_style(entry.record.severity), true,
            entry.record.title);
        NotificationCard* pointer = card.get();
        mounted_tree_->mount(*layer_, std::move(card));
        cards_.push_back(pointer);
    }
    if (overflow_count_ != 0) {
        auto summary = std::make_unique<NotificationCard>(
            *this, overlay_root_id() + "/overflow", "",
            "+" + std::to_string(overflow_count_) + " more",
            NotificationSeverity::Info, false,
            severity_style(NotificationSeverity::Info), false);
        NotificationCard* pointer = summary.get();
        mounted_tree_->mount(*layer_, std::move(summary));
        cards_.push_back(pointer);
    }
    layer_->set_visibility(Visibility::VISIBLE);
    mark_invalidated(InvalidationClass::Arrange);
}

void NotificationCenter::arrange_layer(NotificationLayer&,
                                       layout::LayoutContext& context,
                                       Rect viewport) {
    if (cards_.empty() || viewport.empty()) {
        for (NotificationCard* card : cards_) {
            card->measure(context, Size{0, 0});
            card->arrange(context, Rect{viewport.origin, {0, 0}});
        }
        return;
    }
    const std::size_t visible_count = std::min<std::size_t>(
        cards_.size(), static_cast<std::size_t>(viewport.size.height));
    std::int32_t width = 1;
    for (std::size_t index = 0; index < visible_count; ++index) {
        width = std::max(width, cards_[index]->preferred_width());
    }
    width = std::min(
        viewport.size.width,
        std::min<std::int32_t>(kPreferredNotificationWidth, width));
    const bool right = position_.get().find("right") != std::string::npos;
    const bool bottom = position_.get().find("bottom") != std::string::npos;
    const std::int32_t x = right ? viewport.right() - width
                                 : viewport.origin.x;
    const std::int32_t start_y =
        bottom ? viewport.bottom() - static_cast<std::int32_t>(visible_count)
               : viewport.origin.y;
    for (std::size_t index = 0; index < cards_.size(); ++index) {
        NotificationCard* card = cards_[index];
        if (index >= visible_count) {
            card->measure(context, Size{0, 0});
            card->arrange(context, Rect{Point{x, start_y}, {0, 0}});
            continue;
        }
        card->measure(context, Size{width, 1});
        card->arrange(
            context,
            Rect{x, start_y + static_cast<std::int32_t>(index), width, 1});
    }
}

std::vector<std::string> NotificationCenter::active_ids() const {
    std::vector<std::string> ids;
    ids.reserve(active_.size());
    for (const Active& entry : active_) {
        ids.push_back(entry.record.id);
    }
    return ids;
}

nlohmann::json NotificationCenter::history_json() const {
    nlohmann::json result = nlohmann::json::array();
    for (const Record& record : history_) {
        result.push_back({
            {"id", record.id},
            {"message", record.message},
            {"severity", to_string(record.severity)},
            {"assertive", record.assertive},
            {"posted_ms", record.posted_ms},
            {"ended_ms", record.ended_ms.has_value()
                             ? nlohmann::json(*record.ended_ms)
                             : nlohmann::json(nullptr)},
            {"status", record.status},
            {"reason", record.reason},
            {"title", record.title},
        });
    }
    return result;
}

std::string NotificationCenter::history_text() const {
    if (history_.empty()) {
        return kEmptyPlaceholder;
    }
    std::ostringstream out;
    for (auto record = history_.rbegin(); record != history_.rend(); ++record) {
        out << severity_marker(record->severity) << ' '
            << (record->title.empty()
                    ? record->message
                    : record->title + ": " + record->message)
            << " [" << record->status << "]";
        if (std::next(record) != history_.rend()) {
            out << '\n';
        }
    }
    if (history_evicted_ != 0) {
        out << "\n+" << history_evicted_ << " older";
    }
    return out.str();
}

bool NotificationCenter::open_history() {
    if (mounted_tree_ == nullptr || history_present_pending_) {
        return history_open_ || history_present_pending_;
    }
    if (auto* existing = dynamic_cast<Dialog*>(
            mounted_tree_->find(history_dialog_id()))) {
        existing->set_body(history_text());
        history_open_ = existing->is_open() || existing->open();
        return history_open_;
    }
    history_present_pending_ = true;
    std::weak_ptr<int> guard = alive_;
    const bool queued = mounted_tree_->defer_internal(
        [this, guard] {
            if (!guard.expired()) {
                history_present_pending_ = false;
                present_history_now();
            }
        },
        history_dialog_id() + ":present");
    if (!queued) {
        history_present_pending_ = false;
        diagnose("notification-center '" + std::string(id()) +
                 "' could not queue its history dialog");
    }
    return queued;
}

void NotificationCenter::present_history_now() {
    if (mounted_tree_ == nullptr || !mounted() ||
        mounted_tree_->find(history_dialog_id()) != nullptr) {
        return;
    }
    WidgetConfig config;
    config.id = history_dialog_id();
    config.type_name = "Dialog";
    config.style_role = "dialog";
    auto dialog = std::make_unique<Dialog>(std::move(config));
    dialog->set_title("Notification history");
    dialog->set_body(history_text());
    dialog->set_modal(true);
    dialog->set_dismiss_policy("reject");
    dialog->set_actions(nlohmann::json::array(
        {{{"label", "Close"}, {"role", "cancel"}}}));
    std::weak_ptr<int> guard = alive_;
    dialog->set_close_callback(
        [this, guard](const DialogCloseResult&) {
            if (guard.expired()) {
                return;
            }
            history_open_ = false;
            close_history_host();
        });
    mounted_tree_->mount_owned_overlay_root(*this, std::move(dialog));
    history_open_ = true;
}

void NotificationCenter::close_history_host() {
    if (mounted_tree_ == nullptr) {
        return;
    }
    const std::string host_id = history_dialog_id();
    std::weak_ptr<int> guard = alive_;
    const bool queued = mounted_tree_->defer_internal(
        [this, guard, host_id] {
            if (!guard.expired() && mounted_tree_ != nullptr &&
                mounted_tree_->find(host_id) != nullptr) {
                (void)mounted_tree_->unmount(host_id);
            }
        },
        host_id + ":close");
    if (!queued) {
        diagnose("notification-center '" + std::string(id()) +
                 "' closed history but could not queue host removal");
    }
}

commands::CommandResult NotificationCenter::handle_command(
    std::string_view command, const commands::CommandContext& context) {
    if (command == "notifications.dismiss") {
        std::optional<std::string> notification_id;
        if (context.args.contains("id")) {
            notification_id = context.args.at("id").get<std::string>();
        }
        return dismiss(std::move(notification_id), "command")
                   ? commands::CommandResult::completed()
                   : commands::CommandResult::failed(
                         "notification is not visible");
    }
    if (command == "notifications.dismiss_all") {
        return commands::CommandResult::completed(
            {{"dismissed", dismiss_all("command")}});
    }
    if (command == "notifications.open_history") {
        return open_history()
                   ? commands::CommandResult::completed()
                   : commands::CommandResult::failed(
                         "notification history could not open");
    }
    return commands::CommandResult::failed("unknown notification command");
}

void NotificationCenter::register_commands() {
    if (commands_ == nullptr) {
        return;
    }
    if (!commands_->is_registered("notifications.dismiss")) {
        commands_->register_command(
            "notifications.dismiss", "Dismiss notification",
            {{"id", commands::ArgKind::String, false, false}});
    }
    if (!commands_->is_registered("notifications.dismiss_all")) {
        commands_->register_command("notifications.dismiss_all",
                                    "Dismiss all notifications");
    }
    if (!commands_->is_registered("notifications.open_history")) {
        commands_->register_command("notifications.open_history",
                                    "Open notification history");
    }
    std::weak_ptr<int> guard = alive_;
    for (const std::string command : {
             "notifications.dismiss", "notifications.dismiss_all",
             "notifications.open_history"}) {
        command_handlers_.push_back(commands_->add_handler(
            command, commands::HandlerTier::WidgetLocal, std::string(id()),
            nullptr,
            [this, guard, command](const commands::CommandContext& context) {
                return guard.expired()
                           ? commands::CommandResult::failed(
                                 "notification center was destroyed")
                           : handle_command(command, context);
            }));
    }
}

void NotificationCenter::detach_runtime_services() {
    if (commands_ != nullptr) {
        for (const std::uint64_t handler : command_handlers_) {
            commands_->remove_handler(handler);
        }
    }
    command_handlers_.clear();
    cards_.clear();
    layer_ = nullptr;
    scheduler_ = nullptr;
    commands_ = nullptr;
    mounted_tree_ = nullptr;
    rebuild_pending_ = false;
    history_present_pending_ = false;
    history_open_ = false;
}

void NotificationCenter::on_mount() {
    mounted_tree_ = tree();
    scheduler_ = tree() != nullptr ? tree()->scheduler() : nullptr;
    commands_ = tree() != nullptr ? tree()->command_registry() : nullptr;
    register_commands();
}

void NotificationCenter::on_unmount() {
    cancel_all_expiry();
    detach_runtime_services();
}

Size NotificationCenter::on_measure(layout::LayoutContext&, Size) {
    return Size{0, 0};
}

std::vector<std::string> NotificationCenter::style_parts() const {
    return {"notification", "info", "success", "warning", "error",
            "critical", "overflow"};
}

void NotificationCenter::diagnose(std::string message) const {
    if (mounted_tree_ != nullptr) {
        mounted_tree_->diagnose(std::move(message));
    }
}

nlohmann::json NotificationCenter::inspect() const {
    nlohmann::json out = Widget::inspect();
    nlohmann::json accessible = nlohmann::json::array();
    for (const Active& entry : active_) {
        accessible.push_back({
            {"id", entry.record.id},
            {"role", entry.record.assertive ? "alert" : "status"},
            {"live", entry.record.assertive ? "assertive" : "polite"},
            {"severity", to_string(entry.record.severity)},
            {"message", entry.record.message},
            {"title", entry.record.title.empty()
                          ? nlohmann::json(nullptr)
                          : nlohmann::json(entry.record.title)},
        });
    }
    out["notification_center"] = {
        {"active", active_.size()},
        {"max_visible", max_visible_.get()},
        {"duration", duration_.get()},
        {"position", position_.get()},
        {"severity_styles", severity_styles_.get()},
        {"muted_severities", muted_severities_.get()},
        {"overflow", overflow_count_},
        {"history_count", history_.size()},
        {"history_evicted", history_evicted_},
        {"muted_count", muted_count_},
        {"decision_rejections", decision_rejections_},
        {"delivery_rejections", delivery_rejections_},
        {"history_open", history_open_},
        {"overlay_mounted", layer_ != nullptr},
        {"focus_stealing", false},
        {"layout_resizing", false},
    };
    out["accessibility"] = {
        {"role", "region"},
        {"focusable", false},
        {"notifications", std::move(accessible)},
    };
    return out;
}

} // namespace avui::widgets
