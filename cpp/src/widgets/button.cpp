// Button implementation — file 05 §6.2.2 (AVUI-WID-013/014).
#include <avui/widgets/button.hpp>

#include <algorithm>
#include <utility>

#include <avui/style/engine.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {
namespace {

ButtonVariant variant_from_name(std::string_view value) {
    if (value == "primary") {
        return ButtonVariant::Primary;
    }
    if (value == "danger") {
        return ButtonVariant::Danger;
    }
    return ButtonVariant::Default;
}

std::string variant_name(ButtonVariant value) {
    switch (value) {
    case ButtonVariant::Default: return "default";
    case ButtonVariant::Primary: return "primary";
    case ButtonVariant::Danger: return "danger";
    }
    return "default";
}

std::string normalized_bound_command(std::string value) {
    if (value.rfind("command:", 0) == 0) {
        value.erase(0, 8);
    }
    if (!value.empty() &&
        ((!commands::valid_command_id(value) &&
          !commands::valid_command_alias_id(value)) ||
         value == "widget.activate")) {
        throw PropertyError(
            "button.command: expected a registered semantic command or "
            "declarative command alias other than widget.activate");
    }
    return value;
}

} // namespace

Button::Button(WidgetConfig config)
    : Widget(button_config(std::move(config))),
      text_(&properties(), "text", [] {
          PropertyDeclaration<std::string> d;
          d.invalidation = InvalidationClass::Measure;
          d.config_eligible = true;
          return d;
      }()),
      command_(&properties(), "command", [] {
          PropertyDeclaration<std::string> d;
          d.invalidation = InvalidationClass::Semantics;
          d.normalize = [](const std::string& value) {
              return normalized_bound_command(value);
          };
          d.config_eligible = true;
          return d;
      }()),
      command_args_(&properties(), "command_args", [] {
          PropertyDeclaration<nlohmann::json> d;
          d.initial = nlohmann::json::object();
          d.invalidation = InvalidationClass::Semantics;
          d.normalize = [](const nlohmann::json& value) {
              if (value.is_null()) {
                  return nlohmann::json::object();
              }
              if (!value.is_object()) {
                  throw PropertyError(
                      "button.command_args: expected a JSON object");
              }
              return value;
          };
          d.config_eligible = true;
          return d;
      }()),
      variant_(&properties(), "variant", [] {
          PropertyDeclaration<std::string> d;
          d.initial = "default";
          d.invalidation = InvalidationClass::Style;
          d.normalize = [](const std::string& value) {
              if (value != "default" && value != "primary" &&
                  value != "danger") {
                  throw PropertyError(
                      "button.variant: expected default, primary, or danger");
              }
              return value;
          };
          d.config_eligible = true;
          return d;
      }()),
      confirm_(&properties(), "confirm", [] {
          PropertyDeclaration<std::string> d;
          d.invalidation = InvalidationClass::Semantics;
          d.config_eligible = true;
          return d;
      }()),
      disabled_(&properties(), "disabled", [] {
          PropertyDeclaration<bool> d;
          d.invalidation = InvalidationClass::Style;
          d.config_eligible = true;
          return d;
      }()),
      busy_(&properties(), "busy", [] {
          PropertyDeclaration<bool> d;
          d.invalidation = InvalidationClass::Style;
          return d;
      }()) {
    declare_interaction_dimension("pressed", {"released", "pressed"},
                                  "released");
    declare_interaction_dimension("busy", {"idle", "busy"}, "idle");
    assign_tag("variant:default", tags::Provenance::Code);

    variant_.add_observer([this](const std::string& old_value,
                                 const std::string& new_value) {
        const ButtonVariant old_variant = variant_from_name(old_value);
        variant_value_ = variant_from_name(new_value);
        sync_variant_tag(old_variant, variant_value_);
    });
    disabled_.add_observer(
        [this](const bool&, const bool&) { sync_busy_state(); });
    busy_.add_observer([this](const bool&, const bool& value) {
        set_interaction("busy", value ? "busy" : "idle");
        set_enablement(disabled_.get() || value ? Enablement::DISABLED
                                                : Enablement::ENABLED);
    });
}

Button::~Button() {
    detach_runtime_services();
    alive_.reset();
}

WidgetConfig Button::button_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        config.type_name = "Button";
    }
    if (config.style_role.empty()) {
        config.style_role = "button";
    }
    config.focusable = true;
    config.activation_command = "widget.activate";
    return config;
}

Button::MnemonicText Button::derive_mnemonic(std::string_view source) {
    MnemonicText result;
    result.text.reserve(source.size());
    for (std::size_t i = 0; i < source.size(); ++i) {
        if (source[i] != '&') {
            result.text.push_back(source[i]);
            continue;
        }
        if (i + 1 < source.size() && source[i + 1] == '&') {
            result.text.push_back('&');
            ++i;
            continue;
        }
        if (i + 1 < source.size() && !result.byte_offset.has_value()) {
            result.byte_offset = result.text.size();
            continue;
        }
        // A trailing or subsequent unescaped '&' is literal; only the first
        // mnemonic marker is structural.
        result.text.push_back('&');
    }
    return result;
}

std::string Button::display_text() const {
    return derive_mnemonic(text_.get()).text;
}

std::string Button::accessible_name() const { return display_text(); }

void Button::set_command(std::string command, nlohmann::json args) {
    command = normalized_bound_command(std::move(command));
    if (!args.is_null() && !args.is_object()) {
        throw PropertyError("button.command_args: expected a JSON object");
    }
    PropertyTransaction transaction(properties());
    command_args_.set(std::move(args));
    command_.set(std::move(command));
}

void Button::set_variant(ButtonVariant variant) {
    variant_.set(variant_name(variant));
}

void Button::sync_variant_tag(ButtonVariant old_variant,
                              ButtonVariant next) {
    unassign_tag(tags::Tag::parse("variant:" + variant_name(old_variant)),
                 tags::Provenance::Code);
    assign_tag("variant:" + variant_name(next), tags::Provenance::Code);
}

void Button::set_busy(bool busy) {
    requested_busy_ = busy;
    sync_busy_state();
}

void Button::sync_busy_state() {
    busy_.set(requested_busy_ || runtime_busy_ || confirmation_pending_);
    // An equal busy assignment does not run its observer, but disabled may
    // have changed independently.
    set_enablement(disabled_.get() || busy_.get() ? Enablement::DISABLED
                                                  : Enablement::ENABLED);
}

bool Button::activation_eligible(std::string& reason) const {
    if (busy_.get()) {
        reason = "button '" + std::string(id()) + "' is busy";
        return false;
    }
    if (disabled_.get() || enablement() == Enablement::DISABLED) {
        reason = "button '" + std::string(id()) + "' is disabled";
        return false;
    }
    if (availability() != Availability::AVAILABLE) {
        reason = "button '" + std::string(id()) + "' is " +
                 std::string(to_string(availability()));
        return false;
    }
    if (command_.get().empty()) {
        reason = "button '" + std::string(id()) + "' has no command";
        return false;
    }
    if (commands_ == nullptr) {
        reason = "button '" + std::string(id()) +
                 "' has no command registry";
        return false;
    }
    return true;
}

commands::CommandResult Button::handle_activation(
    const commands::CommandContext& context) {
    std::string reason;
    if (!activation_eligible(reason)) {
        return commands::CommandResult::failed(std::move(reason));
    }

    DeferredActivation activation;
    activation.command = command_.get();
    activation.args = command_args_.get();
    activation.view_id = context.view_id;
    activation.scope_id = context.scope_id;
    activation.trace_id = context.trace_id;

    if (!confirm_.get().empty()) {
        if (confirmations_ == nullptr || runtime_queue_ == nullptr ||
            runtime_scheduler_ == nullptr) {
            return commands::CommandResult::failed(
                "button '" + std::string(id()) +
                "' requires a modal confirmation service and scheduler");
        }
        confirmation_pending_ = true;
        deferred_activation_ = activation;
        sync_busy_state();

        const std::uint64_t generation = ++confirmation_generation_;
        auto mailbox = std::make_shared<std::atomic<int>>(-1);
        confirmation_resolution_ = mailbox;
        std::weak_ptr<int> guard = alive_;
        Button* self = this;
        Queue* queue = runtime_queue_;
        const std::string owner_id(id());
        const auto rejected = confirmation_resolution_rejected_;
        bool accepted = false;
        try {
            accepted = confirmations_->request(
                ConfirmationRequest{std::string(id()), confirm_.get(),
                                    activation.command, activation.args},
                [guard, self, queue, owner_id, generation, mailbox,
                 rejected](bool confirmed) {
                    int expected = -1;
                    if (!mailbox->compare_exchange_strong(
                            expected, confirmed ? 1 : 0,
                            std::memory_order_release,
                            std::memory_order_relaxed)) {
                        return;
                    }
                    Message message;
                    message.lane = Lane::Input;
                    message.coalesce_key = "button.confirm:" + owner_id;
                    message.fn = [guard, self, generation, mailbox] {
                        if (!guard.expired()) {
                            self->consume_confirmation_resolution(
                                generation, mailbox, false);
                        }
                    };
                    if (queue->post(std::move(message)) ==
                        PostResult::Rejected) {
                        rejected->fetch_add(1, std::memory_order_relaxed);
                    }
                });
        } catch (const std::exception& ex) {
            ++confirmation_generation_;
            confirmation_pending_ = false;
            confirmation_resolution_.reset();
            deferred_activation_.reset();
            sync_busy_state();
            return commands::CommandResult::failed(
                "modal confirmation failed: " + std::string(ex.what()));
        }
        if (!accepted) {
            ++confirmation_generation_;
            confirmation_pending_ = false;
            confirmation_resolution_.reset();
            deferred_activation_.reset();
            sync_busy_state();
            return commands::CommandResult::failed(
                "modal confirmation service rejected button '" +
                std::string(id()) + "'");
        }
        arm_confirmation_watchdog(generation, mailbox);
        return commands::CommandResult::completed(
            {{"confirmation", "pending"}});
    }

    commands::CommandResult result = dispatch_bound(activation);
    if (result.status == commands::CommandStatus::Completed ||
        result.status == commands::CommandStatus::Pending) {
        return commands::CommandResult::completed(
            {{"command", activation.command},
             {"async", result.status == commands::CommandStatus::Pending}});
    }
    return commands::CommandResult::failed(
        result.error.empty() ? "button command dispatch failed" : result.error);
}

commands::CommandResult Button::dispatch_bound(
    const DeferredActivation& activation) {
    commands::CommandContext context;
    context.target = this;
    context.view_id = activation.view_id;
    context.scope_id = activation.scope_id;
    context.trace_id = activation.trace_id;
    commands::CommandResult result = commands_->invoke(
        activation.command, activation.args, std::move(context));

    if (result.status == commands::CommandStatus::Pending) {
        active_command_ = activation.command;
        active_correlation_ = result.correlation_id;
        runtime_busy_ = true;
        sync_busy_state();
        arm_busy_warning();
    } else {
        runtime_busy_ = false;
        sync_busy_state();
    }

    if (result.status == commands::CommandStatus::Completed ||
        result.status == commands::CommandStatus::Pending) {
        emit_event("widget.activated",
                   {{"command", activation.command},
                    {"args", activation.args},
                    {"correlation", result.correlation_id}});
    } else if (tree() != nullptr) {
        tree()->diagnose("button '" + std::string(id()) + "' failed to "
                         "dispatch command '" + activation.command + "': " +
                         (result.error.empty() ? "unavailable" : result.error));
    }
    return result;
}

void Button::consume_confirmation_resolution(
    std::uint64_t generation,
    const std::shared_ptr<std::atomic<int>>& mailbox, bool recovered) {
    if (!confirmation_pending_ || generation != confirmation_generation_ ||
        confirmation_resolution_ != mailbox) {
        return;
    }
    const int resolution = mailbox->exchange(-1, std::memory_order_acq_rel);
    if (resolution < 0) {
        return;
    }
    if (recovered) {
        ++confirmation_resolution_recovered_;
    }
    resolve_confirmation(resolution != 0);
}

void Button::arm_confirmation_watchdog(
    std::uint64_t generation,
    const std::shared_ptr<std::atomic<int>>& mailbox) {
    cancel_confirmation_watchdog();
    std::weak_ptr<int> guard = alive_;
    confirmation_watchdog_ = runtime_scheduler_->call_every(
        kButtonConfirmationDeliveryPollMs,
        [this, guard, generation, mailbox] {
            if (!guard.expired() && confirmation_pending_ &&
                generation == confirmation_generation_ &&
                mailbox->load(std::memory_order_acquire) >= 0) {
                consume_confirmation_resolution(generation, mailbox, true);
            }
        }, widget_scope());
}

void Button::cancel_confirmation_watchdog() {
    if (confirmation_watchdog_ != 0 && runtime_scheduler_ != nullptr) {
        runtime_scheduler_->cancel(confirmation_watchdog_);
    }
    confirmation_watchdog_ = 0;
}

void Button::resolve_confirmation(bool confirmed) {
    if (!confirmation_pending_) {
        return;
    }
    cancel_confirmation_watchdog();
    confirmation_pending_ = false;
    confirmation_resolution_.reset();
    std::optional<DeferredActivation> activation =
        std::move(deferred_activation_);
    deferred_activation_.reset();
    if (!confirmed || !mounted() || !activation.has_value()) {
        sync_busy_state();
        return; // cancellation has no command side effect (AVUI-WID-014)
    }
    (void)dispatch_bound(*activation);
}

void Button::observe_command_event(const Event& event) {
    if (active_correlation_.empty() ||
        event.payload.value("correlation", "") != active_correlation_ ||
        event.payload.value("command", "") != active_command_) {
        return;
    }
    if (event.type != "command.completed" && event.type != "command.failed" &&
        event.type != "command.cancelled") {
        return;
    }
    active_correlation_.clear();
    active_command_.clear();
    runtime_busy_ = false;
    cancel_busy_warning();
    sync_busy_state();
}

void Button::arm_busy_warning() {
    cancel_busy_warning();
    if (tree() == nullptr || tree()->scheduler() == nullptr ||
        tree()->command_warning_ms() <= 0) {
        return;
    }
    warning_scheduler_ = tree()->scheduler();
    const std::string command = active_command_;
    const std::string correlation = active_correlation_;
    std::weak_ptr<int> guard = alive_;
    warning_timer_ = warning_scheduler_->call_later(
        tree()->command_warning_ms(), [this, guard, command, correlation] {
            if (guard.expired() || active_command_ != command ||
                active_correlation_ != correlation || tree() == nullptr) {
                return;
            }
            tree()->diagnose("button command '" + command +
                             "' exceeded busy warning threshold for widget '" +
                             std::string(id()) + "'");
            warning_timer_ = 0;
            warning_scheduler_ = nullptr;
        }, widget_scope());
}

void Button::cancel_busy_warning() {
    if (warning_timer_ != 0 && warning_scheduler_ != nullptr) {
        warning_scheduler_->cancel(warning_timer_);
    }
    warning_timer_ = 0;
    warning_scheduler_ = nullptr;
}

void Button::on_mount() {
    WidgetTree* owner = tree();
    if (owner == nullptr) {
        return;
    }
    commands_ = owner->command_registry();
    router_ = owner->router();
    confirmations_ = owner->confirmation_service();
    runtime_queue_ = &owner->queue();
    runtime_scheduler_ = owner->scheduler();

    if (commands_ != nullptr) {
        if (!commands_->is_registered("widget.activate")) {
            commands_->register_command("widget.activate", "Activate widget");
        }
        std::weak_ptr<int> guard = alive_;
        command_handler_ = commands_->add_handler(
            "widget.activate", commands::HandlerTier::WidgetLocal,
            std::string(id()), nullptr,
            [this, guard](const commands::CommandContext& context) {
                if (guard.expired()) {
                    return commands::CommandResult::failed(
                        "button was destroyed before activation");
                }
                return handle_activation(context);
            });
        command_observer_ = commands_->add_observer(
            [this, guard](const Event& event) {
                if (!guard.expired()) {
                    observe_command_event(event);
                }
            });
    }
    if (router_ != nullptr) {
        std::weak_ptr<int> guard = alive_;
        router_handlers_.push_back(router_->add_handler(
            *this, "input.mouse.pressed",
            [this, guard](events::EventContext&) {
                std::string reason;
                if (!guard.expired() && activation_eligible(reason)) {
                    set_interaction("pressed", "pressed");
                }
            }));
        router_handlers_.push_back(router_->add_handler(
            *this, "input.mouse.released",
            [this, guard](events::EventContext&) {
                if (!guard.expired()) {
                    set_interaction("pressed", "released");
                }
            }));
    }
    sync_busy_state();
}

void Button::on_unmount() { detach_runtime_services(); }

void Button::detach_runtime_services() {
    cancel_busy_warning();
    cancel_confirmation_watchdog();
    if (confirmation_pending_ && confirmations_ != nullptr) {
        confirmations_->cancel(id());
    }
    confirmation_pending_ = false;
    ++confirmation_generation_;
    confirmation_resolution_.reset();
    deferred_activation_.reset();
    if (router_ != nullptr) {
        for (const std::uint64_t registration : router_handlers_) {
            router_->remove_handler(registration);
        }
    }
    router_handlers_.clear();
    if (commands_ != nullptr) {
        if (command_handler_ != 0) {
            commands_->remove_handler(command_handler_);
        }
        if (command_observer_ != 0) {
            commands_->remove_observer(command_observer_);
        }
    }
    command_handler_ = 0;
    command_observer_ = 0;
    active_command_.clear();
    active_correlation_.clear();
    runtime_busy_ = false;
    sync_busy_state();
    commands_ = nullptr;
    router_ = nullptr;
    confirmations_ = nullptr;
    runtime_queue_ = nullptr;
    runtime_scheduler_ = nullptr;
}

commands::CommandResult Button::activate(std::string trace_id) {
    if (commands_ == nullptr) {
        return commands::CommandResult::failed(
            "button has no mounted command registry");
    }
    commands::CommandContext context;
    context.target = this;
    context.trace_id = std::move(trace_id);
    return commands_->invoke("widget.activate", nullptr, std::move(context));
}

Size Button::on_measure(layout::LayoutContext&, Size available) {
    const MnemonicText label = derive_mnemonic(text_.get());
    std::uint32_t width = text::text_width(label.text) + 2; // [label]
    if (busy_.get() || disabled_.get() ||
        availability() != Availability::AVAILABLE) {
        width += 2; // state glyph + separator
    }
    return Size{std::min<std::int32_t>(static_cast<std::int32_t>(width),
                                       available.width),
                available.height > 0 ? 1 : 0};
}

void Button::on_paint(Painter& painter) const {
    const Rect content = content_rect();
    if (content.size.width <= 0 || content.size.height <= 0) {
        return;
    }
    painter.fill(content, resolved_style());

    const style::GlyphSet* glyphs = nullptr;
    if (tree() != nullptr && tree()->style_engine() != nullptr) {
        glyphs = &tree()->style_engine()->glyphs();
    }
    const style::GlyphSet ascii = style::GlyphSet::ascii();
    if (glyphs == nullptr) {
        glyphs = &ascii;
    }

    std::string marker;
    if (availability() != Availability::AVAILABLE) {
        marker = glyphs->unavailable_mark + " ";
    } else if (busy_.get()) {
        marker = glyphs->busy_mark + " ";
    } else if (disabled_.get() || enablement() == Enablement::DISABLED) {
        marker = glyphs->disabled_mark + " ";
    }

    const MnemonicText label = derive_mnemonic(text_.get());
    const std::string full = "[" + marker + label.text + "]";
    const std::string rendered = ellipsize(
        full, content.size.width, layout::EllipsisPlacement::End);
    painter.write_text(content.origin, rendered, resolved_part_style("label"));

    if (!label.byte_offset.has_value()) {
        return;
    }
    const std::vector<ClusterSpan> spans = cluster_spans(label.text, {});
    const auto it = std::find_if(spans.begin(), spans.end(), [&](const auto& s) {
        return s.byte == *label.byte_offset;
    });
    if (it == spans.end()) {
        return;
    }
    const std::int32_t x =
        content.origin.x + 1 +
        static_cast<std::int32_t>(text::text_width(marker)) +
        static_cast<std::int32_t>(it->cell);
    if (x >= content.origin.x + content.size.width - 1) {
        return; // the mnemonic was ellipsized away
    }
    const std::size_t index = static_cast<std::size_t>(it - spans.begin());
    const std::size_t end = index + 1 < spans.size()
                                ? spans[index + 1].byte
                                : label.text.size();
    Style mnemonic = resolved_part_style("mnemonic");
    mnemonic.attrs = mnemonic.attrs.with(Attr::Underline);
    painter.write_text(Point{x, content.origin.y},
                       std::string_view(label.text).substr(it->byte,
                                                           end - it->byte),
                       mnemonic);
}

nlohmann::json Button::inspect() const {
    nlohmann::json out = Widget::inspect();
    out["accessibility"] = {{"role", "button"},
                            {"name", accessible_name()},
                            {"enabled", enablement() == Enablement::ENABLED}};
    out["button"] = {{"text", text_.get()},
                     {"command", command_.get()},
                     {"command_args", command_args_.get()},
                     {"variant", variant_.get()},
                     {"confirm", confirm_.get().empty()
                                     ? nlohmann::json(nullptr)
                                     : nlohmann::json(confirm_.get())},
                     {"disabled", disabled_.get()},
                     {"busy", busy_.get()},
                     {"confirmation_pending", confirmation_pending_},
                     {"confirmation_resolution_rejected",
                      confirmation_resolution_rejected_->load(
                          std::memory_order_relaxed)},
                     {"confirmation_resolution_recovered",
                      confirmation_resolution_recovered_},
                     {"active_correlation", active_correlation_}};
    return out;
}

} // namespace avui::widgets
