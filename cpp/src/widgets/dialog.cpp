// Dialog implementation — file 05 §6.3.2 (AVUI-WID-025).
#include <avui/widgets/dialog.hpp>

#include <algorithm>
#include <limits>
#include <set>
#include <utility>

#include <avui/focus/focus_manager.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaxDialogTextBytes = 64 * 1024;
constexpr std::size_t kMaxDialogTitleBytes = 4096;
constexpr std::size_t kMaxDialogActions = 32;
constexpr std::size_t kMaxBodyRows = 4096;
constexpr std::int32_t kPreferredPanelWidth = 72;
constexpr std::int32_t kPreferredBodyRows = 12;
constexpr std::int32_t kWheelRows = 3;

std::string bounded_safe_text(std::string_view value, std::size_t maximum,
                              bool single_line) {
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

const char* role_name(DialogActionRole role) noexcept {
    switch (role) {
    case DialogActionRole::Ordinary: return "ordinary";
    case DialogActionRole::Default: return "default";
    case DialogActionRole::Cancel: return "cancel";
    }
    return "ordinary";
}

DialogActionRole role_from_name(std::string_view role) {
    if (role == "default") {
        return DialogActionRole::Default;
    }
    if (role == "cancel") {
        return DialogActionRole::Cancel;
    }
    return DialogActionRole::Ordinary;
}

const char* variant_name(DialogActionVariant variant) noexcept {
    switch (variant) {
    case DialogActionVariant::Default: return "default";
    case DialogActionVariant::Primary: return "primary";
    case DialogActionVariant::Danger: return "danger";
    }
    return "default";
}

DialogActionVariant variant_from_name(std::string_view variant) {
    if (variant == "primary") {
        return DialogActionVariant::Primary;
    }
    if (variant == "danger") {
        return DialogActionVariant::Danger;
    }
    return DialogActionVariant::Default;
}

bool accepted(const commands::CommandResult& result) {
    return result.status == commands::CommandStatus::Completed ||
           result.status == commands::CommandStatus::Pending;
}

std::string command_failure(const commands::CommandResult& result) {
    if (!result.error.empty()) {
        return result.error;
    }
    switch (result.status) {
    case commands::CommandStatus::Disabled: return "command is disabled";
    case commands::CommandStatus::Unknown: return "command is unknown";
    case commands::CommandStatus::Cancelled: return "command was cancelled";
    case commands::CommandStatus::Failed: return "command failed";
    case commands::CommandStatus::Completed:
    case commands::CommandStatus::Pending: return {};
    }
    return "command failed";
}

WidgetConfig internal_config(std::string id, std::string type,
                             std::string role, bool focusable = false,
                             std::string activation = {}) {
    WidgetConfig config;
    config.id = std::move(id);
    config.type_name = std::move(type);
    config.style_role = std::move(role);
    config.focusable = focusable;
    config.activation_command = std::move(activation);
    return config;
}

std::vector<std::string> wrap_dialog_text(std::string_view value,
                                          std::int32_t width) {
    std::vector<std::string> rows;
    if (width <= 0) {
        return rows;
    }
    const auto append_line = [&](std::string_view line,
                                 std::vector<std::string>& output) {
        if (output.size() >= kMaxBodyRows) {
            return;
        }
        if (line.empty()) {
            output.emplace_back();
            return;
        }
        std::string current;
        std::int32_t cells = 0;
        for (const text::GraphemeCluster& cluster :
             text::grapheme_clusters(line)) {
            const std::string_view grapheme =
                line.substr(cluster.byte_offset, cluster.byte_length);
            const std::int32_t cluster_width = std::max<std::int32_t>(
                1, text::grapheme_width(grapheme));
            if (!current.empty() && cells + cluster_width > width) {
                output.push_back(std::move(current));
                if (output.size() >= kMaxBodyRows) {
                    return;
                }
                current.clear();
                cells = 0;
            }
            if (cluster_width <= width) {
                current.append(grapheme.data(), grapheme.size());
                cells += cluster_width;
            }
        }
        if (!current.empty() && output.size() < kMaxBodyRows) {
            output.push_back(std::move(current));
        }
    };

    std::size_t start = 0;
    while (start <= value.size() && rows.size() < kMaxBodyRows) {
        const std::size_t newline = value.find('\n', start);
        const std::size_t end =
            newline == std::string_view::npos ? value.size() : newline;
        append_line(value.substr(start, end - start), rows);
        if (newline == std::string_view::npos) {
            break;
        }
        start = newline + 1;
    }
    if (rows.empty() && !value.empty()) {
        rows.emplace_back();
    }
    return rows;
}

std::int32_t longest_line_width(std::string_view value) {
    std::uint32_t longest = 0;
    std::size_t start = 0;
    while (start <= value.size()) {
        const std::size_t newline = value.find('\n', start);
        const std::size_t end =
            newline == std::string_view::npos ? value.size() : newline;
        longest = std::max(longest, text::text_width(value.substr(start,
                                                                  end - start)));
        if (newline == std::string_view::npos) {
            break;
        }
        start = newline + 1;
    }
    return static_cast<std::int32_t>(std::min<std::uint32_t>(
        longest, static_cast<std::uint32_t>(kPreferredPanelWidth)));
}

} // namespace

class DialogActionWidget final : public Widget {
  public:
    DialogActionWidget(std::string id, Dialog& owner, std::size_t index)
        : Widget(internal_config(std::move(id), "DialogAction",
                                 "dialog-action", true, "dialog.action")),
          owner_(owner), index_(index) {
        if (index_ < owner_.specs_.size()) {
            assign_tag("variant:" +
                           std::string(variant_name(
                               owner_.specs_[index_].variant)),
                       tags::Provenance::Code);
        }
    }

    ~DialogActionWidget() override {
        alive_.reset();
        detach();
    }

    Size on_measure(layout::LayoutContext&, Size available) override {
        const DialogAction* action =
            index_ < owner_.specs_.size() ? &owner_.specs_[index_] : nullptr;
        const std::uint32_t label_width =
            action == nullptr ? 0 : text::text_width(action->label);
        return Size{std::min<std::int32_t>(
                        available.width,
                        std::max<std::int32_t>(3, static_cast<std::int32_t>(
                                                       label_width) +
                                                       2)),
                    std::min<std::int32_t>(available.height, 1)};
    }

    void on_paint(Painter& painter) const override {
        if (content_rect().empty() || index_ >= owner_.specs_.size()) {
            return;
        }
        const DialogAction& action = owner_.specs_[index_];
        Style style = resolved_style();
        if (action.role == DialogActionRole::Default) {
            style = style.merge(owner_.resolved_part_style("action-default"));
        } else if (action.role == DialogActionRole::Cancel) {
            style = style.merge(owner_.resolved_part_style("action-cancel"));
        }
        if (action.variant == DialogActionVariant::Primary) {
            style = style.merge(owner_.resolved_part_style("action-primary"));
        } else if (action.variant == DialogActionVariant::Danger) {
            style = style.merge(owner_.resolved_part_style("action-danger"));
        }
        if (tree() != nullptr && tree()->focus_state(*this) == Focus::FOCUSED) {
            style.attrs = style.attrs.with(Attr::Reverse);
        }
        if (enablement() == Enablement::DISABLED) {
            style.attrs = style.attrs.with(Attr::Dim);
        }
        painter.fill(content_rect(), style);
        const std::string label = "[" + action.label + "]";
        painter.write_text(
            content_rect().origin,
            ellipsize(label, content_rect().size.width,
                      layout::EllipsisPlacement::End),
            style);
    }

    nlohmann::json inspect() const override {
        nlohmann::json out = Widget::inspect();
        if (index_ < owner_.specs_.size()) {
            const DialogAction& action = owner_.specs_[index_];
            out["accessibility"] = {
                {"role", "button"},
                {"name", action.label},
                {"action_role", role_name(action.role)},
                {"enabled", enablement() == Enablement::ENABLED},
            };
        }
        return out;
    }

    void on_mount() override {
        commands_ = tree() != nullptr ? tree()->command_registry() : nullptr;
        if (commands_ == nullptr) {
            return;
        }
        if (!commands_->is_registered("dialog.action")) {
            commands_->register_command("dialog.action", "Invoke dialog action");
        }
        std::weak_ptr<int> guard = alive_;
        handler_ = commands_->add_handler(
            "dialog.action", commands::HandlerTier::WidgetLocal,
            std::string(id()), nullptr,
            [this, guard](const commands::CommandContext& context) {
                if (guard.expired()) {
                    return commands::CommandResult::failed(
                        "dialog action was destroyed");
                }
                return owner_.activate_action(index_, context)
                           ? commands::CommandResult::completed()
                           : commands::CommandResult::failed(
                                 "dialog action was not accepted");
            });
    }

    void on_unmount() override { detach(); }

  private:
    void detach() {
        if (commands_ != nullptr && handler_ != 0) {
            commands_->remove_handler(handler_);
        }
        handler_ = 0;
        commands_ = nullptr;
    }

    Dialog& owner_;
    std::size_t index_ = 0;
    commands::CommandRegistry* commands_ = nullptr;
    std::uint64_t handler_ = 0;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

class DialogBodyViewport final : public Widget {
  public:
    DialogBodyViewport(std::string id, Dialog& owner)
        : Widget(internal_config(std::move(id), "DialogBodyViewport",
                                 "dialog-body")),
          owner_(owner) {}

    Size on_measure(layout::LayoutContext&, Size available) override {
        return available;
    }

    void on_arrange(layout::LayoutContext& context, Rect content) override {
        owner_.arrange_body(*this, context, content);
    }

    void on_paint(Painter& painter) const override {
        painter.fill(content_rect(), owner_.resolved_part_style("body"));
        if (owner_.body_widget_ == nullptr) {
            owner_.paint_text_body(painter, content_rect());
        }
    }

  protected:
    void paint_children(Painter& painter) const override {
        Painter sub = painter.sub_painter(content_rect());
        for (std::size_t index = 0; index < child_count(); ++index) {
            child_widget(index)->paint(sub);
        }
        painter.absorb_dropped(sub.dropped_writes());
    }

  private:
    Dialog& owner_;
};

class DialogPanel final : public Widget {
  public:
    DialogPanel(std::string id, Dialog& owner)
        : Widget(internal_config(std::move(id), "DialogPanel",
                                 "dialog-panel")),
          owner_(owner) {
        auto body = std::make_unique<DialogBodyViewport>(
            std::string(this->id()) + "/body", owner_);
        body_ = body.get();
        add_child(std::move(body));
    }

    ~DialogPanel() override {
        alive_.reset();
        detach();
    }

    DialogBodyViewport& body_viewport() const { return *body_; }

    Size on_measure(layout::LayoutContext&, Size available) override {
        return available;
    }

    void on_arrange(layout::LayoutContext& context, Rect) override {
        body_->measure(context, owner_.body_rect_.size);
        body_->arrange(context, owner_.body_rect_);

        const std::size_t count = owner_.action_widgets_.size();
        if (count == 0 || owner_.action_row_rect_.empty()) {
            for (DialogActionWidget* action : owner_.action_widgets_) {
                action->measure(context, Size{0, 0});
                action->arrange(context,
                                Rect{owner_.action_row_rect_.origin, {0, 0}});
            }
            return;
        }
        const std::int32_t gaps = static_cast<std::int32_t>(count - 1);
        const std::int32_t available =
            std::max<std::int32_t>(0,
                                   owner_.action_row_rect_.size.width - gaps);
        const std::int32_t base =
            count == 0 ? 0
                       : available / static_cast<std::int32_t>(count);
        const std::int32_t extra =
            count == 0 ? 0
                       : available % static_cast<std::int32_t>(count);
        std::int32_t x = owner_.action_row_rect_.origin.x;
        for (std::size_t index = 0; index < count; ++index) {
            DialogActionWidget& action = *owner_.action_widgets_[index];
            const std::int32_t width =
                base + (static_cast<std::int32_t>(index) < extra ? 1 : 0);
            action.set_enablement(owner_.action_enabled(index, &action)
                                      ? Enablement::ENABLED
                                      : Enablement::DISABLED);
            action.measure(context, Size{width, 1});
            action.arrange(context,
                           Rect{x, owner_.action_row_rect_.origin.y, width, 1});
            x += width + 1;
        }
    }

    void on_paint(Painter& painter) const override {
        const Rect panel = content_rect();
        if (panel.empty()) {
            return;
        }
        painter.fill(panel, owner_.resolved_style());
        if (owner_.body_rect_.origin.y > panel.origin.y) {
            Rect title{panel.origin.x, panel.origin.y, panel.size.width, 1};
            painter.fill(title, owner_.resolved_part_style("title"));
            painter.write_text(
                Point{title.origin.x + (title.size.width > 1 ? 1 : 0),
                      title.origin.y},
                ellipsize(owner_.title(),
                          std::max<std::int32_t>(0, title.size.width - 2),
                          layout::EllipsisPlacement::End),
                owner_.resolved_part_style("title"));
        }
        if (!owner_.action_row_rect_.empty()) {
            painter.fill(owner_.action_row_rect_,
                         owner_.resolved_part_style("action-row"));
        }
    }

    void on_mount() override {
        router_ = tree() != nullptr ? tree()->router() : nullptr;
        if (router_ == nullptr) {
            return;
        }
        std::weak_ptr<int> guard = alive_;
        handlers_.push_back(router_->add_handler(
            *this, "input.key.pressed",
            [this, guard](events::EventContext& context) {
                if (guard.expired()) {
                    return;
                }
                const std::string key =
                    context.event().payload.value("key", "");
                const bool repeat =
                    context.event().payload.value("repeat", false);
                bool handled = true;
                if (key == "Esc") {
                    if (!repeat) {
                        context.dispatch_command(
                            owner_.dismiss_policy() == "dismiss"
                                ? "overlay.dismiss"
                                : owner_.default_cancel_command());
                    }
                } else if (key == "Enter") {
                    if (!repeat) {
                        context.dispatch_command(
                            owner_.default_accept_command());
                    }
                } else if (key == "Tab") {
                    if (owner_.focus_ != nullptr) {
                        owner_.focus_->focus_next("dialog-tab");
                    }
                } else if (key == "Shift+Tab") {
                    if (owner_.focus_ != nullptr) {
                        owner_.focus_->focus_previous("dialog-shift-tab");
                    }
                } else if (key == "PageUp") {
                    owner_.scroll_body(-std::max<std::int32_t>(
                        1, owner_.body_rect_.size.height));
                } else if (key == "PageDown") {
                    owner_.scroll_body(std::max<std::int32_t>(
                        1, owner_.body_rect_.size.height));
                } else if (key == "Home" || key == "Ctrl+Home") {
                    owner_.scroll_body_edge(false);
                } else if (key == "End" || key == "Ctrl+End") {
                    owner_.scroll_body_edge(true);
                } else {
                    handled = false;
                }
                if (handled) {
                    context.mark_handled();
                }
            }));
        handlers_.push_back(router_->add_handler(
            *this, "input.mouse.wheel",
            [this, guard](events::EventContext& context) {
                if (guard.expired()) {
                    return;
                }
                const std::int64_t delta =
                    context.event().payload.value<std::int64_t>("delta_y", 0);
                if (delta != 0) {
                    owner_.scroll_body(-delta * kWheelRows);
                    context.mark_handled();
                }
            }));
    }

    void on_unmount() override { detach(); }

  private:
    void detach() {
        if (router_ != nullptr) {
            for (const std::uint64_t handler : handlers_) {
                router_->remove_handler(handler);
            }
        }
        handlers_.clear();
        router_ = nullptr;
    }

    Dialog& owner_;
    DialogBodyViewport* body_ = nullptr;
    events::Router* router_ = nullptr;
    std::vector<std::uint64_t> handlers_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

class DialogLayer final : public Widget {
  public:
    DialogLayer(std::string id, Dialog& owner)
        : Widget(internal_config(std::move(id), "DialogLayer",
                                 "dialog-overlay")),
          owner_(owner) {
        auto panel = std::make_unique<DialogPanel>(
            std::string(this->id()) + "/panel", owner_);
        panel_ = panel.get();
        add_child(std::move(panel));
    }

    ~DialogLayer() override {
        alive_.reset();
        detach();
    }

    DialogPanel& panel() const { return *panel_; }

    Size on_measure(layout::LayoutContext&, Size available) override {
        return available;
    }

    void on_arrange(layout::LayoutContext& context, Rect content) override {
        owner_.arrange_panel(*panel_, context, content);
    }

    void on_mount() override {
        router_ = tree() != nullptr ? tree()->router() : nullptr;
        if (router_ == nullptr) {
            return;
        }
        std::weak_ptr<int> guard = alive_;
        handler_ = router_->add_handler(
            *this, "input.mouse.pressed",
            [this, guard](events::EventContext& context) {
                if (guard.expired() || owner_.modal()) {
                    return; // modal outside presses are owned by FocusManager
                }
                const Point point{context.event().payload.value("x", 0),
                                  context.event().payload.value("y", 0)};
                if (panel_->frame_rect().contains(point)) {
                    return;
                }
                if (owner_.dismiss_policy() == "dismiss") {
                    owner_.dismiss(context.event().trace_id);
                } else {
                    owner_.diagnose("modeless dialog '" +
                                    std::string(owner_.id()) +
                                    "' rejected an outside pointer press");
                }
                context.mark_handled();
            });
    }

    void on_unmount() override { detach(); }

  private:
    void detach() {
        if (router_ != nullptr && handler_ != 0) {
            router_->remove_handler(handler_);
        }
        handler_ = 0;
        router_ = nullptr;
    }

    Dialog& owner_;
    DialogPanel* panel_ = nullptr;
    events::Router* router_ = nullptr;
    std::uint64_t handler_ = 0;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

WidgetConfig Dialog::dialog_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        config.type_name = "Dialog";
    }
    if (config.style_role.empty()) {
        config.style_role = "dialog";
    }
    config.focusable = false;
    config.activation_command.clear();
    return config;
}

nlohmann::json Dialog::normalize_actions(const nlohmann::json& value) {
    if (!value.is_array()) {
        throw PropertyError("dialog.actions: expected an array");
    }
    if (value.size() > kMaxDialogActions) {
        throw PropertyError("dialog.actions: action count exceeds 32");
    }
    nlohmann::json normalized = nlohmann::json::array();
    bool found_default = false;
    bool found_cancel = false;
    const std::set<std::string> allowed = {"args", "command", "label",
                                           "role", "variant"};
    for (std::size_t index = 0; index < value.size(); ++index) {
        const nlohmann::json& source = value[index];
        if (!source.is_object()) {
            throw PropertyError("dialog.actions[" + std::to_string(index) +
                                "]: expected an object");
        }
        for (auto member = source.begin(); member != source.end(); ++member) {
            if (allowed.count(member.key()) == 0) {
                throw PropertyError("dialog.actions[" +
                                    std::to_string(index) + "]." +
                                    member.key() + ": unknown member");
            }
        }
        if (source.contains("label") && !source.at("label").is_string()) {
            throw PropertyError("dialog.actions[" + std::to_string(index) +
                                "].label: expected a string");
        }
        if (source.contains("command") &&
            !source.at("command").is_string()) {
            throw PropertyError("dialog.actions[" + std::to_string(index) +
                                "].command: expected a string");
        }
        std::string command = source.value("command", "");
        if (command.rfind("command:", 0) == 0) {
            command.erase(0, 8);
        }
        if (!command.empty() &&
            (!commands::valid_command_alias_id(command) ||
             command == "dialog.action" || command == "dialog.accept" ||
             command == "dialog.cancel" || command == "dialog.dismiss")) {
            throw PropertyError("dialog.actions[" + std::to_string(index) +
                                "].command: invalid or recursive command ID");
        }
        const nlohmann::json args = source.value(
            "args", nlohmann::json::object());
        if (!args.is_object()) {
            throw PropertyError("dialog.actions[" + std::to_string(index) +
                                "].args: expected an object");
        }
        const std::string role = source.value("role", "ordinary");
        if (role != "ordinary" && role != "default" && role != "cancel") {
            throw PropertyError("dialog.actions[" + std::to_string(index) +
                                "].role: expected ordinary, default, or cancel");
        }
        if (role == "default" && std::exchange(found_default, true)) {
            throw PropertyError(
                "dialog.actions: at most one default action is allowed");
        }
        if (role == "cancel" && std::exchange(found_cancel, true)) {
            throw PropertyError(
                "dialog.actions: at most one cancel action is allowed");
        }
        const std::string variant = source.value("variant", "default");
        if (variant != "default" && variant != "primary" &&
            variant != "danger") {
            throw PropertyError("dialog.actions[" + std::to_string(index) +
                                "].variant: expected default, primary, or danger");
        }
        std::string label = bounded_safe_text(
            source.value("label", ""), kMaxDialogTitleBytes, true);
        if (label.empty()) {
            label = role == "default" ? "OK"
                    : role == "cancel" ? "Cancel"
                                       : (command.empty() ? "Action" : command);
        }
        normalized.push_back({{"label", std::move(label)},
                              {"command", std::move(command)},
                              {"args", args},
                              {"role", role},
                              {"variant", variant}});
    }
    return normalized;
}

std::vector<DialogAction>
Dialog::parse_actions(const nlohmann::json& value) {
    std::vector<DialogAction> result;
    result.reserve(value.size());
    for (const nlohmann::json& item : value) {
        DialogAction action;
        action.label = item.at("label").get<std::string>();
        action.command = item.at("command").get<std::string>();
        action.args = item.at("args");
        action.role = role_from_name(item.at("role").get<std::string>());
        action.variant =
            variant_from_name(item.at("variant").get<std::string>());
        result.push_back(std::move(action));
    }
    return result;
}

DialogShowHandle::DialogShowHandle(std::string correlation_id)
    : correlation_id_(std::move(correlation_id)) {
    if (correlation_id_.empty()) {
        throw std::invalid_argument(
            "avui::widgets::DialogShowHandle: correlation ID must be a "
            "non-empty string");
    }
}

std::optional<DialogCloseResult> DialogShowHandle::consume() {
    if (consumed_) {
        return std::nullopt;
    }
    consumed_ = true;
    if (failure_.has_value()) {
        throw *failure_;
    }
    return result_;
}

void DialogShowHandle::deliver(const DialogCloseResult& result) {
    if (!result_.has_value()) {
        result_ = result;
    }
}

void DialogShowHandle::fail(Error error) {
    if (!failure_.has_value()) {
        failure_ = std::move(error);
    }
}

Dialog::Dialog(WidgetConfig config)
    : Widget(dialog_config(std::move(config))),
      title_(&properties(), "title", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Measure;
          declaration.normalize = [](const std::string& value) {
              return bounded_safe_text(value, kMaxDialogTitleBytes, true);
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      body_(&properties(), "body", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Measure;
          declaration.normalize = [](const std::string& value) {
              return bounded_safe_text(value, kMaxDialogTextBytes, false);
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      actions_(&properties(), "actions", [] {
          PropertyDeclaration<nlohmann::json> declaration;
          declaration.initial = nlohmann::json::array();
          declaration.invalidation = InvalidationClass::Measure;
          declaration.normalize = [](const nlohmann::json& value) {
              return normalize_actions(value);
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      modal_(&properties(), "modal", [] {
          PropertyDeclaration<bool> declaration;
          declaration.initial = true;
          declaration.invalidation = InvalidationClass::Full;
          declaration.config_eligible = true;
          return declaration;
      }()),
      dismiss_policy_(&properties(), "dismiss_policy", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.initial = "reject";
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.normalize = [](const std::string& value) {
              if (value != "reject" && value != "dismiss") {
                  throw PropertyError(
                      "dialog.dismiss_policy: expected reject or dismiss");
              }
              return value;
          };
          declaration.config_eligible = true;
          return declaration;
      }()) {
    set_visibility(Visibility::HIDDEN);
    declare_interaction_dimension("open", {"closed", "open"}, "closed");
    actions_.add_observer([this](const nlohmann::json&,
                                 const nlohmann::json& value) {
        specs_ = parse_actions(value);
        body_scroll_ = 0;
        schedule_rebuild();
    });
    modal_.add_observer(
        [this](const bool&, const bool&) { schedule_rebuild(); });
    dismiss_policy_.add_observer([this](const std::string&,
                                        const std::string&) {
        schedule_rebuild();
    });
    body_.add_observer([this](const std::string&, const std::string&) {
        body_scroll_ = 0;
    });
}

Dialog::~Dialog() {
    alive_.reset();
    detach_runtime_services();
}

Widget& Dialog::set_body_widget(std::unique_ptr<Widget> widget) {
    if (widget == nullptr) {
        throw WidgetError("dialog.body: null widget subtree");
    }
    if (mounted() || body_widget_ != nullptr || child_count() != 0) {
        throw WidgetError(
            "dialog.body: widget subtree must be assigned exactly once before mount");
    }
    body_widget_ = widget.get();
    return add_child(std::move(widget));
}

std::string Dialog::overlay_root_id() const {
    return std::string(id()) + "/__dialog_overlay";
}

void Dialog::diagnose(std::string message) const {
    if (mounted_tree_ != nullptr) {
        mounted_tree_->diagnose(std::move(message));
    }
}

void Dialog::schedule_open() {
    if (opening_pending_ || open_ || mounted_tree_ == nullptr) {
        return;
    }
    opening_pending_ = true;
    std::weak_ptr<int> guard = alive_;
    const bool queued = mounted_tree_->defer_internal(
        [this, guard] {
            if (!guard.expired()) {
                opening_pending_ = false;
                open(invoker_trace_id_);
            }
        },
        overlay_root_id() + ":open");
    if (!queued) {
        opening_pending_ = false;
        diagnose("dialog '" + std::string(id()) +
                 "' could not queue its open mutation");
    }
}

bool Dialog::open(std::string trace_id) {
    if (open_ || opening_pending_) {
        return false;
    }
    if (mounted_tree_ == nullptr || focus_ == nullptr) {
        diagnose("dialog '" + std::string(id()) +
                 "' cannot open without mounted overlay/focus services");
        return false;
    }
    invoker_trace_id_ = std::move(trace_id);
    if (const focus::ScopeConfig* active = focus_->active_scope()) {
        invoker_scope_id_ = active->id;
    }
    if (router_ != nullptr && router_->dispatch_depth() != 0) {
        schedule_open();
        return opening_pending_;
    }
    if (!present_visual(true)) {
        return false;
    }
    open_ = true;
    auto_open_pending_ = false;
    set_interaction("open", "open");
    mark_invalidated(InvalidationClass::Full);
    return true;
}

bool Dialog::present_visual(bool announce) {
    if (mounted_tree_ == nullptr || focus_ == nullptr) {
        return false;
    }

    // Recover a hidden stale overlay left behind only when the bounded
    // internal lane rejected a prior deferred close.
    if (Widget* stale = mounted_tree_->find(overlay_root_id())) {
        if (body_widget_ != nullptr && body_widget_->mounted() &&
            body_widget_->parent_widget() != this && mounted()) {
            mounted_tree_->reparent(*body_widget_, this);
        }
        (void)stale;
        if (!mounted_tree_->unmount(overlay_root_id())) {
            diagnose("dialog '" + std::string(id()) +
                     "' could not recover its stale overlay");
            return false;
        }
    }

    auto layer = std::make_unique<DialogLayer>(overlay_root_id(), *this);
    DialogPanel* panel = &layer->panel();
    DialogBodyViewport* viewport = &panel->body_viewport();
    render::OverlayOptions options;
    options.modal = modal();
    try {
        mounted_tree_->mount_owned_overlay_root(*this, std::move(layer),
                                                options);
        panel_ = panel;
        body_viewport_ = viewport;
        if (body_widget_ != nullptr && body_widget_->mounted()) {
            mounted_tree_->reparent(*body_widget_, body_viewport_);
        }
        rebuild_action_widgets(*panel_);
    } catch (const std::exception& error) {
        panel_ = nullptr;
        body_viewport_ = nullptr;
        action_widgets_.clear();
        if (body_widget_ != nullptr && body_widget_->mounted() &&
            body_widget_->parent_widget() != this && mounted()) {
            try {
                mounted_tree_->reparent(*body_widget_, this);
            } catch (...) {
                diagnose("dialog '" + std::string(id()) +
                         "' could not recover its body after an overlay "
                         "construction failure");
                body_widget_ = nullptr;
            }
        }
        if (mounted_tree_->find(overlay_root_id()) != nullptr) {
            (void)mounted_tree_->unmount(overlay_root_id());
        }
        diagnose("dialog '" + std::string(id()) +
                 "' could not mount its overlay: " + error.what());
        return false;
    }

    // Make the panel itself the fallback only when no body/action target is
    // eligible. This prevents the focus sentinel from entering normal Tab
    // order while guaranteeing that a modal never traps an empty scope.
    panel_->set_focusable(false);
    const events::Node* default_target = nullptr;
    for (std::size_t index = 0; index < specs_.size(); ++index) {
        if (specs_[index].role == DialogActionRole::Default &&
            action_enabled(index, action_widgets_[index])) {
            default_target = action_widgets_[index];
            break;
        }
    }
    if (default_target == nullptr) {
        for (const events::Node* candidate : events::preorder(*panel_)) {
            if (candidate != panel_ && focus_->eligible_in(*candidate, *panel_)) {
                default_target = candidate;
                break;
            }
        }
    }
    if (default_target == nullptr) {
        panel_->set_focusable(true);
        default_target = panel_;
    }

    focus::ScopeConfig scope;
    scope.id = overlay_root_id();
    scope.root = panel_;
    scope.default_target = default_target;
    scope.modal = modal();
    scope.outside_press = dismiss_policy() == "dismiss"
                              ? focus::OutsidePressPolicy::Dismiss
                              : focus::OutsidePressPolicy::Reject;
    std::weak_ptr<int> guard = alive_;
    focus_->push_scope(std::move(scope), "dialog-opened");
    const focus::ScopeConfig* active = focus_->active_scope();
    if (active == nullptr || active->id != overlay_root_id()) {
        remove_visual(true);
        diagnose("dialog '" + std::string(id()) +
                 "' could not establish its focus scope");
        return false;
    }
    focus_->set_outside_dismiss_handler(
        overlay_root_id(), [this, guard] {
            if (!guard.expired()) {
                outside_dismissed();
            }
        });
    if (announce) {
        emit_event("dialog.opened",
                   {{"modal", modal()},
                    {"dismiss_policy", dismiss_policy()},
                    {"title", title()}});
    }
    return true;
}

void Dialog::rebuild_action_widgets(DialogPanel& panel) {
    action_widgets_.clear();
    action_widgets_.reserve(specs_.size());
    for (std::size_t index = 0; index < specs_.size(); ++index) {
        auto action = std::make_unique<DialogActionWidget>(
            overlay_root_id() + "/panel/action/" + std::to_string(index),
            *this, index);
        DialogActionWidget* raw = action.get();
        mounted_tree_->mount(panel, std::move(action));
        raw->set_enablement(action_enabled(index, raw)
                                ? Enablement::ENABLED
                                : Enablement::DISABLED);
        action_widgets_.push_back(raw);
    }
}

void Dialog::schedule_rebuild() {
    if (!open_ || rebuild_pending_ || mounted_tree_ == nullptr) {
        return;
    }
    rebuild_pending_ = true;
    std::weak_ptr<int> guard = alive_;
    const bool queued = mounted_tree_->defer_internal(
        [this, guard] {
            if (!guard.expired()) {
                rebuild_pending_ = false;
                rebuild_visual();
            }
        },
        overlay_root_id() + ":rebuild");
    if (!queued) {
        rebuild_pending_ = false;
        diagnose("dialog '" + std::string(id()) +
                 "' could not queue its visual rebuild");
    }
}

void Dialog::rebuild_visual() {
    if (!open_ || mounted_tree_ == nullptr) {
        return;
    }
    remove_visual();
    if (!present_visual(false)) {
        open_ = false;
        set_interaction("open", "closed");
        diagnose("dialog '" + std::string(id()) +
                 "' closed because its updated visual could not be rebuilt");
    }
    mark_invalidated(InvalidationClass::Full);
}

void Dialog::remove_visual(bool scope_already_popped) {
    if (mounted_tree_ == nullptr) {
        panel_ = nullptr;
        body_viewport_ = nullptr;
        action_widgets_.clear();
        return;
    }
    if (!scope_already_popped && focus_ != nullptr) {
        const focus::ScopeConfig* active = focus_->active_scope();
        if (active != nullptr && active->id == overlay_root_id()) {
            focus_->pop_scope("dialog-closed");
        }
    }

    Widget* layer = mounted_tree_->find(overlay_root_id());
    if (layer == nullptr) {
        panel_ = nullptr;
        body_viewport_ = nullptr;
        action_widgets_.clear();
        return;
    }
    const bool deferred = router_ != nullptr && router_->dispatch_depth() != 0;
    if (deferred) {
        layer->set_visibility(Visibility::HIDDEN);
        WidgetTree* owner_tree = mounted_tree_;
        const std::string root_id = overlay_root_id();
        std::weak_ptr<int> guard = alive_;
        const bool queued = mounted_tree_->defer_internal(
            [this, guard, owner_tree, root_id] {
                if (guard.expired()) {
                    return;
                }
                if (body_widget_ != nullptr && body_widget_->mounted() &&
                    body_widget_->parent_widget() != this && mounted()) {
                    owner_tree->reparent(*body_widget_, this);
                }
                if (owner_tree->find(root_id) != nullptr) {
                    (void)owner_tree->unmount(root_id);
                }
            },
            root_id + ":close");
        if (!queued) {
            diagnose("dialog '" + std::string(id()) +
                     "' hid its overlay but could not queue removal; the next "
                     "open or owner unmount will recover it");
        }
    } else {
        if (body_widget_ != nullptr && body_widget_->mounted() &&
            body_widget_->parent_widget() != this && mounted()) {
            mounted_tree_->reparent(*body_widget_, this);
        }
        (void)mounted_tree_->unmount(overlay_root_id());
    }
    panel_ = nullptr;
    body_viewport_ = nullptr;
    action_widgets_.clear();
}

bool Dialog::close_with_role(std::string role,
                             std::optional<std::size_t> action_index,
                             std::string command, std::string correlation,
                             std::string reason, bool scope_already_popped) {
    if (!open_) {
        return false;
    }
    invoker_trace_id_.clear();
    remove_visual(scope_already_popped);
    open_ = false;
    auto_open_pending_ = false;
    set_interaction("open", "closed");
    mark_invalidated(InvalidationClass::Full);

    DialogCloseResult result{std::move(role), action_index,
                             std::move(command), std::move(correlation),
                             std::move(reason)};
    emit_event("dialog.closed",
               {{"role", result.role},
                {"action_index",
                 result.action_index.has_value()
                     ? nlohmann::json(*result.action_index)
                     : nlohmann::json(nullptr)},
                {"command", result.command.empty()
                                ? nlohmann::json(nullptr)
                                : nlohmann::json(result.command)},
                {"correlation", result.correlation_id},
                {"reason", result.reason}});
    CloseCallback callback = close_callback_;
    if (callback) {
        std::weak_ptr<int> guard = alive_;
        try {
            callback(result);
        } catch (const std::exception& error) {
            if (!guard.expired()) {
                diagnose("dialog '" + std::string(id()) +
                         "' close callback failed: " + error.what());
            }
        } catch (...) {
            if (!guard.expired()) {
                diagnose(
                    "dialog '" + std::string(id()) +
                    "' close callback failed with a non-standard exception");
            }
        }
    }
    return true;
}

void Dialog::outside_dismissed() {
    (void)close_with_role("dismiss", std::nullopt, {}, {}, "outside-press",
                          true);
}

bool Dialog::action_enabled(std::size_t index,
                            const events::Node* target) const {
    if (index >= specs_.size()) {
        return false;
    }
    const DialogAction& action = specs_[index];
    if (action.command.empty()) {
        return true;
    }
    if (commands_ == nullptr) {
        return false;
    }
    commands::CommandContext context;
    context.target = target != nullptr ? target : this;
    context.view_id = invoker_view_id_;
    context.scope_id = open_ ? overlay_root_id() : invoker_scope_id_;
    context.trace_id = invoker_trace_id_;
    return commands_->is_enabled(action.command, context);
}

bool Dialog::activate_action(std::size_t index,
                             const commands::CommandContext& incoming) {
    if (!open_ || index >= specs_.size()) {
        return false;
    }
    const DialogAction action = specs_[index];
    std::string correlation;
    if (!action.command.empty()) {
        if (commands_ == nullptr || !action_enabled(index, incoming.target)) {
            diagnose("dialog '" + std::string(id()) + "' action '" +
                     action.label + "' is disabled");
            return false;
        }
        commands::CommandContext context;
        context.target = incoming.target != nullptr ? incoming.target : this;
        context.view_id = incoming.view_id.empty() ? invoker_view_id_
                                                   : incoming.view_id;
        context.scope_id = incoming.scope_id.empty() ? overlay_root_id()
                                                     : incoming.scope_id;
        context.trace_id = incoming.trace_id;
        const commands::CommandResult result =
            commands_->invoke(action.command, action.args, std::move(context));
        if (!accepted(result)) {
            diagnose("dialog '" + std::string(id()) + "' action command '" +
                     action.command + "' failed: " + command_failure(result));
            return false;
        }
        correlation = result.correlation_id;
    }
    return close_with_role(role_name(action.role), index, action.command,
                           std::move(correlation), "action");
}

commands::CommandResult Dialog::handle_control(
    std::string_view command, const commands::CommandContext& context) {
    if (!open_) {
        return commands::CommandResult::failed("dialog is closed");
    }
    if (command == "overlay.dismiss" && dismiss_policy() != "dismiss") {
        return commands::CommandResult::failed(
            "dialog dismissal is rejected by policy");
    }
    if (command == "dialog.dismiss" || command == "overlay.dismiss") {
        return close_with_role("dismiss", std::nullopt, {}, {}, "command")
                   ? commands::CommandResult::completed()
                   : commands::CommandResult::failed("dialog could not dismiss");
    }
    const DialogActionRole desired = command == "dialog.accept"
                                         ? DialogActionRole::Default
                                         : DialogActionRole::Cancel;
    for (std::size_t index = 0; index < specs_.size(); ++index) {
        if (specs_[index].role == desired) {
            return activate_action(index, context)
                       ? commands::CommandResult::completed()
                       : commands::CommandResult::failed(
                             "dialog action was not accepted");
        }
    }
    const std::string role = desired == DialogActionRole::Default
                                 ? "default"
                                 : "cancel";
    return close_with_role(role, std::nullopt, {}, {}, "command")
               ? commands::CommandResult::completed()
               : commands::CommandResult::failed("dialog could not close");
}

bool Dialog::accept(std::string trace_id) {
    commands::CommandContext context;
    context.target = this;
    context.view_id = invoker_view_id_;
    context.scope_id = open_ ? overlay_root_id() : invoker_scope_id_;
    context.trace_id = std::move(trace_id);
    return handle_control("dialog.accept", context).status ==
           commands::CommandStatus::Completed;
}

bool Dialog::cancel(std::string trace_id) {
    commands::CommandContext context;
    context.target = this;
    context.view_id = invoker_view_id_;
    context.scope_id = open_ ? overlay_root_id() : invoker_scope_id_;
    context.trace_id = std::move(trace_id);
    return handle_control("dialog.cancel", context).status ==
           commands::CommandStatus::Completed;
}

bool Dialog::dismiss(std::string trace_id) {
    commands::CommandContext context;
    context.target = this;
    context.view_id = invoker_view_id_;
    context.scope_id = open_ ? overlay_root_id() : invoker_scope_id_;
    context.trace_id = std::move(trace_id);
    return handle_control("dialog.dismiss", context).status ==
           commands::CommandStatus::Completed;
}

void Dialog::register_commands() {
    if (commands_ == nullptr) {
        return;
    }
    const std::pair<const char*, const char*> metadata[] = {
        {"dialog.accept", "Accept dialog"},
        {"dialog.cancel", "Cancel dialog"},
        {"dialog.dismiss", "Dismiss dialog"},
        {"dialog.action", "Invoke dialog action"},
        {"overlay.dismiss", "Dismiss topmost overlay"},
    };
    for (const auto& [name, title] : metadata) {
        if (!commands_->is_registered(name)) {
            commands_->register_command(name, title);
        }
    }
    std::weak_ptr<int> guard = alive_;
    for (const std::string command : {"dialog.accept", "dialog.cancel",
                                      "dialog.dismiss"}) {
        const auto handler = [this, guard, command](
                                 const commands::CommandContext& context) {
            if (guard.expired()) {
                return commands::CommandResult::failed(
                    "dialog was destroyed");
            }
            return handle_control(command, context);
        };
        command_handlers_.push_back(commands_->add_handler(
            command, commands::HandlerTier::WidgetLocal, std::string(id()),
            nullptr, handler));
        command_handlers_.push_back(commands_->add_handler(
            command, commands::HandlerTier::ViewScope, overlay_root_id(),
            nullptr, handler));
    }
    const auto overlay_handler = [this, guard](
                                     const commands::CommandContext& context) {
        if (guard.expired()) {
            return commands::CommandResult::failed("dialog was destroyed");
        }
        return handle_control("overlay.dismiss", context);
    };
    command_handlers_.push_back(commands_->add_handler(
        "overlay.dismiss", commands::HandlerTier::ViewScope,
        overlay_root_id(),
        [this, guard](const commands::CommandContext&) {
            return !guard.expired() && open_ && dismiss_policy() == "dismiss";
        },
        overlay_handler,
        [](const commands::CommandContext&) {
            return "topmost dialog is not dismissible by policy";
        }));
}

void Dialog::on_mount() {
    mounted_tree_ = tree();
    commands_ = tree() != nullptr ? tree()->command_registry() : nullptr;
    router_ = tree() != nullptr ? tree()->router() : nullptr;
    focus_ = tree() != nullptr ? tree()->focus_manager() : nullptr;
    register_commands();
    auto_open_pending_ = auto_open_;
    if (auto_open_pending_ && focus_ != nullptr &&
        focus_->active_scope() != nullptr) {
        schedule_open();
    }
}

void Dialog::on_ready() {
    if (auto_open_pending_ && !open_) {
        schedule_open();
    }
}

void Dialog::detach_runtime_services() {
    if (commands_ != nullptr) {
        for (const std::uint64_t handler : command_handlers_) {
            commands_->remove_handler(handler);
        }
    }
    command_handlers_.clear();
    commands_ = nullptr;
    router_ = nullptr;
    focus_ = nullptr;
    mounted_tree_ = nullptr;
    panel_ = nullptr;
    body_viewport_ = nullptr;
    action_widgets_.clear();
    open_ = false;
    opening_pending_ = false;
    rebuild_pending_ = false;
}

void Dialog::on_unmount() { detach_runtime_services(); }

void Dialog::arrange_panel(DialogPanel& panel,
                           layout::LayoutContext& context, Rect viewport) {
    if (viewport.empty()) {
        panel_rect_ = Rect{viewport.origin, {0, 0}};
        body_rect_ = panel_rect_;
        action_row_rect_ = panel_rect_;
        panel.measure(context, Size{0, 0});
        panel.arrange(context, panel_rect_);
        return;
    }

    const std::int32_t max_width =
        std::max<std::int32_t>(1, std::min(viewport.size.width,
                                           kPreferredPanelWidth));
    std::int32_t preferred_content =
        std::max<std::int32_t>(text::text_width(title()),
                               longest_line_width(body()));
    std::int32_t action_width = 0;
    for (const DialogAction& action : specs_) {
        action_width += static_cast<std::int32_t>(text::text_width(action.label)) +
                        2;
    }
    if (!specs_.empty()) {
        action_width += static_cast<std::int32_t>(specs_.size() - 1);
    }
    preferred_content = std::max(preferred_content, action_width);
    const std::int32_t panel_width = std::min(
        max_width,
        std::max<std::int32_t>(std::min<std::int32_t>(20, max_width),
                               preferred_content + 2));
    const std::int32_t inner_width = std::max<std::int32_t>(0, panel_width - 2);

    body_rows_ = wrap_dialog_text(body(), inner_width);
    std::int32_t body_preferred = static_cast<std::int32_t>(body_rows_.size());
    if (body_widget_ != nullptr && body_widget_->mounted()) {
        const Size measured = body_widget_->measure(
            context, Size{inner_width, static_cast<std::int32_t>(kMaxBodyRows)});
        body_preferred = measured.height;
    }
    body_extent_ = static_cast<std::size_t>(
        std::max<std::int32_t>(0, body_preferred));

    const std::int32_t action_height = specs_.empty() ? 0 : 1;
    const std::int32_t wanted_height =
        1 + std::max<std::int32_t>(1, std::min(body_preferred,
                                               kPreferredBodyRows)) +
        action_height;
    const std::int32_t panel_height =
        std::max<std::int32_t>(1,
                               std::min(viewport.size.height, wanted_height));
    panel_rect_ = Rect{
        viewport.origin.x + (viewport.size.width - panel_width) / 2,
        viewport.origin.y + (viewport.size.height - panel_height) / 2,
        panel_width, panel_height};

    const std::int32_t actual_action_height =
        action_height != 0 ? 1 : 0;
    const std::int32_t title_height =
        panel_height > actual_action_height ? 1 : 0;
    const std::int32_t body_height = std::max<std::int32_t>(
        0, panel_height - title_height - actual_action_height);
    body_rect_ = Rect{panel_rect_.origin.x + (panel_width > 1 ? 1 : 0),
                      panel_rect_.origin.y + title_height,
                      std::max<std::int32_t>(0, panel_width - 2), body_height};
    action_row_rect_ = actual_action_height == 0
                           ? Rect{panel_rect_.origin, {0, 0}}
                           : Rect{body_rect_.origin.x,
                                  panel_rect_.bottom() - 1,
                                  body_rect_.size.width, 1};
    const std::size_t visible =
        static_cast<std::size_t>(std::max<std::int32_t>(0, body_height));
    const std::size_t maximum =
        body_extent_ > visible ? body_extent_ - visible : 0;
    body_scroll_ = std::min(body_scroll_, maximum);

    panel.measure(context, panel_rect_.size);
    panel.arrange(context, panel_rect_);
}

void Dialog::arrange_body(DialogBodyViewport&,
                          layout::LayoutContext& context, Rect content) {
    if (body_widget_ == nullptr || !body_widget_->mounted()) {
        return;
    }
    const std::int32_t height = std::max<std::int32_t>(
        content.size.height,
        static_cast<std::int32_t>(std::min<std::size_t>(
            body_extent_, static_cast<std::size_t>(
                              std::numeric_limits<std::int32_t>::max()))));
    body_widget_->arrange(
        context,
        Rect{content.origin.x,
             content.origin.y - static_cast<std::int32_t>(body_scroll_),
             content.size.width, height});
}

void Dialog::paint_text_body(Painter& painter, const Rect& content) const {
    if (content.empty()) {
        return;
    }
    const Style style = resolved_part_style("body");
    const std::size_t visible = static_cast<std::size_t>(content.size.height);
    for (std::size_t row = 0; row < visible; ++row) {
        const std::size_t source = body_scroll_ + row;
        if (source >= body_rows_.size()) {
            break;
        }
        painter.write_text(
            Point{content.origin.x,
                  content.origin.y + static_cast<std::int32_t>(row)},
            ellipsize(body_rows_[source], content.size.width, std::nullopt),
            style);
    }
}

void Dialog::scroll_body(std::int64_t delta) {
    const std::size_t visible = static_cast<std::size_t>(
        std::max<std::int32_t>(0, body_rect_.size.height));
    const std::size_t maximum =
        body_extent_ > visible ? body_extent_ - visible : 0;
    const std::int64_t current = static_cast<std::int64_t>(body_scroll_);
    const std::int64_t bounded = std::max<std::int64_t>(
        0, std::min<std::int64_t>(static_cast<std::int64_t>(maximum),
                                  current + delta));
    if (body_scroll_ != static_cast<std::size_t>(bounded)) {
        body_scroll_ = static_cast<std::size_t>(bounded);
        mark_invalidated(InvalidationClass::Arrange);
    }
}

void Dialog::scroll_body_edge(bool end) {
    const std::size_t visible = static_cast<std::size_t>(
        std::max<std::int32_t>(0, body_rect_.size.height));
    const std::size_t next =
        end && body_extent_ > visible ? body_extent_ - visible : 0;
    if (body_scroll_ != next) {
        body_scroll_ = next;
        mark_invalidated(InvalidationClass::Arrange);
    }
}

nlohmann::json Dialog::inspect() const {
    nlohmann::json out = Widget::inspect();
    nlohmann::json actions = nlohmann::json::array();
    for (std::size_t index = 0; index < specs_.size(); ++index) {
        const DialogAction& action = specs_[index];
        actions.push_back({
            {"index", index},
            {"label", action.label},
            {"command", action.command.empty()
                            ? nlohmann::json(nullptr)
                            : nlohmann::json(action.command)},
            {"role", role_name(action.role)},
            {"variant", variant_name(action.variant)},
            {"enabled", action_enabled(index)},
        });
    }
    const auto rect_json = [](Rect rect) {
        return nlohmann::json{{"x", rect.origin.x},
                              {"y", rect.origin.y},
                              {"width", rect.size.width},
                              {"height", rect.size.height}};
    };
    out["dialog"] = {
        {"open", open_},
        {"modal", modal()},
        {"dismiss_policy", dismiss_policy()},
        {"body_kind", body_widget_ == nullptr ? "text" : "widget"},
        {"body_scroll", body_scroll_},
        {"body_rows", body_extent_},
        {"panel", rect_json(panel_rect_)},
        {"body_viewport", rect_json(body_rect_)},
        {"action_row", rect_json(action_row_rect_)},
        {"actions", std::move(actions)},
    };
    out["accessibility"] = {
        {"role", "dialog"},
        {"name", title()},
        {"modal", modal()},
        {"background_inert", modal() && open_},
        {"focus_trapped", modal() && open_},
    };
    return out;
}

// -------------------------------------------------------------------------
// DialogConfirmationService
// -------------------------------------------------------------------------

DialogConfirmationService::~DialogConfirmationService() {
    alive_.reset();
    detach();
}

void DialogConfirmationService::attach(WidgetTree& tree) {
    if (tree_ != nullptr && tree_ != &tree) {
        throw WidgetError(
            "dialog.confirmation: service is already attached to another tree");
    }
    tree_ = &tree;
}

void DialogConfirmationService::detach() {
    if (tree_ != nullptr && active_.has_value()) {
        if (auto* dialog = dynamic_cast<Dialog*>(
                tree_->find(active_->host_id))) {
            dialog->set_close_callback({});
        }
        if (tree_->find(active_->host_id) != nullptr) {
            (void)tree_->unmount(active_->host_id);
        }
    }
    pending_.clear();
    active_.reset();
    present_pending_ = false;
    tree_ = nullptr;
}

std::size_t DialogConfirmationService::pending_count() const noexcept {
    return pending_.size() + (active_.has_value() ? 1U : 0U);
}

bool DialogConfirmationService::owner_known(std::string_view owner_id) const {
    if (active_.has_value() && active_->owner_id == owner_id) {
        return true;
    }
    return std::any_of(pending_.begin(), pending_.end(),
                       [owner_id](const Pending& pending) {
                           return pending.request.owner_id == owner_id;
                       });
}

void DialogConfirmationService::diagnose(std::string message) const {
    if (tree_ != nullptr) {
        tree_->diagnose(std::move(message));
    }
}

bool DialogConfirmationService::request(ConfirmationRequest request,
                                        Resolution resolution) {
    if (tree_ == nullptr || !resolution || request.owner_id.empty() ||
        tree_->find(request.owner_id) == nullptr ||
        owner_known(request.owner_id) || pending_count() >= 64) {
        return false;
    }
    request.prompt =
        bounded_safe_text(request.prompt, kMaxDialogTextBytes, false);
    pending_.push_back(Pending{std::move(request), std::move(resolution)});
    if (!active_.has_value() && !present_pending_) {
        schedule_present();
        if (!present_pending_) {
            pending_.pop_back();
            return false;
        }
    }
    return true;
}

void DialogConfirmationService::schedule_present() {
    if (tree_ == nullptr || active_.has_value() || pending_.empty() ||
        present_pending_) {
        return;
    }
    present_pending_ = true;
    std::weak_ptr<int> guard = alive_;
    const bool queued = tree_->defer_internal(
        [this, guard] {
            if (!guard.expired()) {
                present_pending_ = false;
                present_next();
            }
        },
        "dialog.confirmation:present");
    if (!queued) {
        present_pending_ = false;
        diagnose("dialog confirmation queue could not schedule presentation");
    }
}

void DialogConfirmationService::present_next() {
    if (tree_ == nullptr || active_.has_value()) {
        return;
    }
    while (!pending_.empty()) {
        Pending pending = std::move(pending_.front());
        pending_.pop_front();
        Widget* owner = tree_->find(pending.request.owner_id);
        if (owner == nullptr) {
            continue;
        }
        const std::string host_id =
            pending.request.owner_id + "/__confirmation_dialog";
        if (tree_->find(host_id) != nullptr) {
            (void)tree_->unmount(host_id);
        }

        WidgetConfig config;
        config.id = host_id;
        auto dialog = std::make_unique<Dialog>(std::move(config));
        dialog->set_title("Confirm");
        dialog->set_body(pending.request.prompt);
        dialog->set_modal(true);
        dialog->set_dismiss_policy("reject");
        dialog->set_actions(nlohmann::json::array(
            {{{"label", "Cancel"},
              {"role", "cancel"},
              {"variant", "default"}},
             {{"label", "OK"},
              {"role", "default"},
              {"variant", "primary"}}}));
        std::weak_ptr<int> guard = alive_;
        const std::string owner_id = pending.request.owner_id;
        dialog->set_close_callback(
            [this, guard, owner_id](const DialogCloseResult& result) {
                if (!guard.expired() && active_.has_value() &&
                    active_->owner_id == owner_id) {
                    finish_active(result.role == "default");
                }
            });
        active_ = Active{owner_id, host_id, std::move(pending.resolution)};
        try {
            tree_->mount_owned_overlay_root(*owner, std::move(dialog));
            return;
        } catch (const std::exception& error) {
            Resolution rejected = std::move(active_->resolution);
            active_.reset();
            diagnose("dialog confirmation for '" + owner_id +
                     "' could not mount: " + error.what());
            try {
                rejected(false);
            } catch (...) {
                diagnose("dialog confirmation rejection callback failed");
            }
        }
    }
}

void DialogConfirmationService::finish_active(bool confirmed) {
    if (tree_ == nullptr || !active_.has_value()) {
        return;
    }
    Active finished = std::move(*active_);
    active_.reset();
    WidgetTree* owner_tree = tree_;
    const auto cleanup = [owner_tree, id = finished.host_id] {
        if (owner_tree->find(id) != nullptr) {
            (void)owner_tree->unmount(id);
        }
    };
    const bool dispatching = tree_->router() != nullptr &&
                             tree_->router()->dispatch_depth() != 0;
    if (dispatching) {
        if (!tree_->defer_internal(cleanup, finished.host_id + ":remove")) {
            diagnose("dialog confirmation host could not queue removal; a "
                     "later request or owner unmount will recover it");
        }
    } else {
        cleanup();
    }
    try {
        finished.resolution(confirmed);
    } catch (const std::exception& error) {
        diagnose("dialog confirmation resolution failed: " +
                 std::string(error.what()));
    } catch (...) {
        diagnose("dialog confirmation resolution failed with a non-standard "
                 "exception");
    }
    schedule_present();
}

bool DialogConfirmationService::cancel(std::string_view owner_id) {
    const auto found = std::find_if(
        pending_.begin(), pending_.end(), [owner_id](const Pending& pending) {
            return pending.request.owner_id == owner_id;
        });
    if (found != pending_.end()) {
        pending_.erase(found);
        return true;
    }
    if (!active_.has_value() || active_->owner_id != owner_id) {
        return false;
    }
    const std::string host_id = active_->host_id;
    active_.reset(); // cancellation intentionally does not resolve
    if (tree_ != nullptr) {
        if (auto* dialog = dynamic_cast<Dialog*>(tree_->find(host_id))) {
            dialog->set_close_callback({});
            (void)dialog->dismiss();
        }
        WidgetTree* owner_tree = tree_;
        const auto cleanup = [owner_tree, host_id] {
            if (owner_tree->find(host_id) != nullptr) {
                (void)owner_tree->unmount(host_id);
            }
        };
        const bool dispatching = tree_->router() != nullptr &&
                                 tree_->router()->dispatch_depth() != 0;
        if (dispatching) {
            if (!tree_->defer_internal(cleanup, host_id + ":cancel")) {
                diagnose("cancelled dialog confirmation could not queue host "
                         "removal");
            }
        } else {
            cleanup();
        }
    }
    schedule_present();
    return true;
}

} // namespace avui::widgets
