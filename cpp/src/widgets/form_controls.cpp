// Form-control implementation — file 05 §6.3.1 (AVUI-WID-023).
#include <avui/widgets/form_controls.hpp>

#include <algorithm>
#include <set>
#include <utility>

#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {
namespace {

std::string bounded_label(const std::string& value,
                          std::string_view property) {
    if (value.size() > kMaxFormLabelBytes) {
        throw PropertyError(std::string(property) +
                            ": label exceeds the 64 KiB bound");
    }
    return value;
}

std::string normalized_form_command(std::string value,
                                    std::string_view property) {
    if (value.rfind("command:", 0) == 0) {
        value.erase(0, 8);
    }
    if (!value.empty() &&
        ((!commands::valid_command_id(value) &&
          !commands::valid_command_alias_id(value)) ||
         value == "form.toggle" || value == "form.select_option")) {
        throw PropertyError(std::string(property) +
                            ": expected a registered semantic command or "
                            "declarative alias other than a form activation "
                            "command");
    }
    return value;
}

bool accepted(const commands::CommandResult& result) {
    return result.status == commands::CommandStatus::Completed ||
           result.status == commands::CommandStatus::Pending;
}

std::string result_error(const commands::CommandResult& result) {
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

} // namespace

// --- Checkbox / Toggle ---

BooleanControl::BooleanControl(WidgetConfig config, BooleanControlKind kind)
    : Widget(control_config(std::move(config), kind)), kind_(kind),
      checked_(&properties(), "checked", [] {
          PropertyDeclaration<bool> declaration;
          declaration.invalidation = InvalidationClass::Style;
          declaration.serializable = true;
          declaration.config_eligible = true;
          return declaration;
      }()),
      label_(&properties(), "label", [kind] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Measure;
          declaration.normalize = [kind](const std::string& value) {
              return bounded_label(value,
                                   kind == BooleanControlKind::Checkbox
                                       ? "checkbox.label"
                                       : "toggle.label");
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      command_(&properties(), "command", [kind] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.normalize = [kind](const std::string& value) {
              return normalized_form_command(
                  value, kind == BooleanControlKind::Checkbox
                             ? "checkbox.command"
                             : "toggle.command");
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      invalid_(&properties(), "invalid", [] {
          PropertyDeclaration<bool> declaration;
          declaration.invalidation = InvalidationClass::Style;
          declaration.config_eligible = true;
          return declaration;
      }()),
      disabled_(&properties(), "disabled", [] {
          PropertyDeclaration<bool> declaration;
          declaration.invalidation = InvalidationClass::Style;
          declaration.config_eligible = true;
          return declaration;
      }()) {
    declare_interaction_dimension("checked", {"unchecked", "checked"},
                                  "unchecked");
    declare_interaction_dimension("validity", {"valid", "invalid"},
                                  "valid");
    checked_.add_observer(
        [this](const bool&, const bool&) { sync_checked_state(); });
    invalid_.add_observer(
        [this](const bool&, const bool&) { sync_invalid_state(); });
    disabled_.add_observer(
        [this](const bool&, const bool&) { sync_disabled_state(); });
    declare_persistence_field(
        PersistenceField{"checked", "boolean", false, Sensitivity::Public,
                         "stable boolean form value"});
}

BooleanControl::~BooleanControl() {
    detach_runtime_services();
    alive_.reset();
}

WidgetConfig BooleanControl::control_config(WidgetConfig config,
                                            BooleanControlKind kind) {
    const bool checkbox = kind == BooleanControlKind::Checkbox;
    if (config.type_name.empty() || config.type_name == "Widget") {
        config.type_name = checkbox ? "Checkbox" : "Toggle";
    }
    if (config.style_role.empty()) {
        config.style_role = checkbox ? "checkbox" : "switch";
    }
    config.focusable = true;
    config.activation_command = "form.toggle";
    return config;
}

const char* BooleanControl::control_name() const noexcept {
    return kind_ == BooleanControlKind::Checkbox ? "checkbox" : "toggle";
}

const char* BooleanControl::semantic_role() const noexcept {
    return kind_ == BooleanControlKind::Checkbox ? "checkbox" : "switch";
}

void BooleanControl::sync_checked_state() {
    set_interaction("checked", checked_.get() ? "checked" : "unchecked");
}

void BooleanControl::sync_invalid_state() {
    set_interaction("validity", invalid_.get() ? "invalid" : "valid");
}

void BooleanControl::sync_disabled_state() {
    set_enablement(disabled_.get() ? Enablement::DISABLED
                                   : Enablement::ENABLED);
}

std::string BooleanControl::indicator() const {
    if (kind_ == BooleanControlKind::Checkbox) {
        return checked_.get() ? "[x]" : "[ ]";
    }
    return checked_.get() ? "<ON>" : "<off>";
}

std::string BooleanControl::status_marker() const {
    std::string marker;
    if (availability() != Availability::AVAILABLE) {
        marker += '?';
    }
    if (invalid_.get()) {
        marker += '!';
    }
    if (disabled_.get() || enablement() == Enablement::DISABLED) {
        marker += '-';
    }
    return marker;
}

commands::CommandResult BooleanControl::dispatch_bound(
    bool next, const commands::CommandContext& source_context) {
    if (command_.get().empty()) {
        return commands::CommandResult::completed();
    }
    if (commands_ == nullptr) {
        return commands::CommandResult::failed(
            std::string(control_name()) + " has no command registry");
    }
    commands::CommandContext context;
    context.target = this;
    context.view_id = source_context.view_id;
    context.scope_id = source_context.scope_id;
    context.trace_id = source_context.trace_id;
    return commands_->invoke(command_.get(), {{"checked", next}},
                             std::move(context));
}

commands::CommandResult BooleanControl::handle_toggle(
    const commands::CommandContext& context) {
    if (disabled_.get() || enablement() == Enablement::DISABLED) {
        return commands::CommandResult::failed(
            std::string(control_name()) + " '" + std::string(id()) +
            "' is disabled");
    }
    if (availability() != Availability::AVAILABLE) {
        return commands::CommandResult::failed(
            std::string(control_name()) + " '" + std::string(id()) +
            "' is not available");
    }

    const bool previous = checked_.get();
    const bool next = !previous;
    commands::CommandResult bound = dispatch_bound(next, context);
    if (!accepted(bound)) {
        const std::string error = result_error(bound);
        if (tree() != nullptr) {
            tree()->diagnose(std::string(control_name()) + " '" +
                             std::string(id()) +
                             "' retained its prior value: " + error);
        }
        return commands::CommandResult::failed(error);
    }

    checked_.set(next);
    emit_event("form.value_changed",
               {{"control", control_name()},
                {"previous", previous},
                {"value", next},
                {"command", command_.get()},
                {"correlation", bound.correlation_id}});
    return commands::CommandResult::completed(
        {{"value", next},
         {"async", bound.status == commands::CommandStatus::Pending},
         {"correlation", bound.correlation_id}});
}

void BooleanControl::on_mount() {
    if (tree() == nullptr) {
        return;
    }
    commands_ = tree()->command_registry();
    if (commands_ != nullptr) {
        if (!commands_->is_registered("form.toggle")) {
            commands_->register_command("form.toggle", "Toggle form value");
        }
        std::weak_ptr<int> guard = alive_;
        command_handler_ = commands_->add_handler(
            "form.toggle", commands::HandlerTier::WidgetLocal,
            std::string(id()), nullptr,
            [this, guard](const commands::CommandContext& context) {
                if (guard.expired()) {
                    return commands::CommandResult::failed(
                        "form control was destroyed before activation");
                }
                return handle_toggle(context);
            });
    }
    sync_checked_state();
    sync_invalid_state();
    sync_disabled_state();
}

void BooleanControl::on_unmount() { detach_runtime_services(); }

void BooleanControl::detach_runtime_services() {
    if (commands_ != nullptr && command_handler_ != 0) {
        commands_->remove_handler(command_handler_);
    }
    command_handler_ = 0;
    commands_ = nullptr;
}

commands::CommandResult BooleanControl::activate(std::string trace_id) {
    if (commands_ == nullptr) {
        return commands::CommandResult::failed(
            std::string(control_name()) +
            " has no mounted command registry");
    }
    commands::CommandContext context;
    context.target = this;
    context.trace_id = std::move(trace_id);
    return commands_->invoke("form.toggle", nullptr, std::move(context));
}

Size BooleanControl::on_measure(layout::LayoutContext&, Size available) {
    const std::uint32_t width =
        text::text_width(status_marker()) + text::text_width(indicator()) +
        (label_.get().empty() ? 0u : 1u + text::text_width(label_.get()));
    return Size{std::min<std::int32_t>(static_cast<std::int32_t>(width),
                                       available.width),
                available.height > 0 ? 1 : 0};
}

void BooleanControl::on_paint(Painter& painter) const {
    const Rect content = content_rect();
    if (content.size.width <= 0 || content.size.height <= 0) {
        return;
    }
    painter.fill(content, resolved_style());
    const std::string prefix = status_marker() + indicator();
    const std::string rendered_prefix = ellipsize(
        prefix, content.size.width, layout::EllipsisPlacement::End);
    painter.write_text(content.origin, rendered_prefix,
                       resolved_part_style("indicator"));
    const std::int32_t used =
        static_cast<std::int32_t>(text::text_width(rendered_prefix));
    if (label_.get().empty() || used >= content.size.width) {
        return;
    }
    const std::int32_t separator = used + 1 <= content.size.width ? 1 : 0;
    const std::string rendered_label = ellipsize(
        label_.get(), content.size.width - used - separator,
        layout::EllipsisPlacement::End);
    painter.write_text(Point{content.origin.x + used + separator,
                             content.origin.y},
                       rendered_label, resolved_part_style("label"));
}

nlohmann::json BooleanControl::inspect() const {
    nlohmann::json out = Widget::inspect();
    out[control_name()] = {{"checked", checked_.get()},
                           {"label", label_.get()},
                           {"command", command_.get()},
                           {"invalid", invalid_.get()},
                           {"disabled", disabled_.get()}};
    out["accessibility"] = {{"role", semantic_role()},
                            {"name", label_.get()},
                            {"checked", checked_.get()},
                            {"invalid", invalid_.get()},
                            {"enabled",
                             enablement() == Enablement::ENABLED}};
    return out;
}

// --- Radio selection model ---

bool RadioSelectionModel::contains(std::string_view value) const {
    return std::any_of(options_.begin(), options_.end(),
                       [value](const RadioOption& option) {
                           return option.value == value;
                       });
}

void RadioSelectionModel::replace_options(
    std::vector<RadioOption> options, std::string_view retained_value) {
    options_ = std::move(options);
    value_ = contains(retained_value) ? std::string(retained_value) : "";
    cursor_.reset();
    if (!value_.empty()) {
        const auto selected =
            std::find_if(options_.begin(), options_.end(), [&](const auto& o) {
                return o.value == value_ && !o.disabled;
            });
        if (selected != options_.end()) {
            cursor_ = static_cast<std::size_t>(selected - options_.begin());
        }
    }
    if (!cursor_.has_value()) {
        const auto first = std::find_if(options_.begin(), options_.end(),
                                        [](const auto& o) {
                                            return !o.disabled;
                                        });
        if (first != options_.end()) {
            cursor_ = static_cast<std::size_t>(first - options_.begin());
        }
    }
}

bool RadioSelectionModel::select(std::string_view value) {
    const auto selected = std::find_if(
        options_.begin(), options_.end(),
        [value](const RadioOption& option) { return option.value == value; });
    if (!value.empty() && selected == options_.end()) {
        return false;
    }
    if (value_ == value) {
        return false;
    }
    value_ = std::string(value);
    if (selected != options_.end() && !selected->disabled) {
        cursor_ = static_cast<std::size_t>(selected - options_.begin());
    }
    return true;
}

bool RadioSelectionModel::set_cursor(std::size_t index) {
    if (index >= options_.size() || options_[index].disabled ||
        cursor_ == index) {
        return false;
    }
    cursor_ = index;
    return true;
}

bool RadioSelectionModel::move_cursor(int delta) {
    if (delta == 0 || options_.empty()) {
        return false;
    }
    if (!cursor_.has_value()) {
        if (delta > 0) {
            for (std::size_t i = 0; i < options_.size(); ++i) {
                if (!options_[i].disabled) {
                    cursor_ = i;
                    return true;
                }
            }
        } else {
            for (std::size_t i = options_.size(); i-- > 0;) {
                if (!options_[i].disabled) {
                    cursor_ = i;
                    return true;
                }
            }
        }
        return false;
    }
    std::ptrdiff_t index = static_cast<std::ptrdiff_t>(*cursor_) + delta;
    while (index >= 0 &&
           index < static_cast<std::ptrdiff_t>(options_.size())) {
        if (!options_[static_cast<std::size_t>(index)].disabled) {
            cursor_ = static_cast<std::size_t>(index);
            return true;
        }
        index += delta;
    }
    return false;
}

const RadioOption* RadioSelectionModel::cursor_option() const {
    return cursor_.has_value() ? &options_[*cursor_] : nullptr;
}

// --- RadioGroup ---

RadioGroup::RadioGroup(WidgetConfig config)
    : Widget(radio_config(std::move(config))), selection_(),
      label_(&properties(), "label", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Measure;
          declaration.normalize = [](const std::string& value) {
              return bounded_label(value, "radio-group.label");
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      options_(&properties(), "options", [] {
          PropertyDeclaration<nlohmann::json> declaration;
          declaration.initial = nlohmann::json::array();
          declaration.invalidation = InvalidationClass::Measure;
          declaration.normalize = [](const nlohmann::json& value) {
              return canonical_options(parse_options(value));
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      value_(&properties(), "value", [this] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Style;
          declaration.serializable = true;
          declaration.normalize = [this](const std::string& value) {
              if (value.size() > kMaxRadioValueBytes) {
                  throw PropertyError(
                      "radio-group.value exceeds the 128-byte bound");
              }
              if (!value.empty() && !selection_.contains(value)) {
                  throw PropertyError("radio-group.value '" + value +
                                      "' is not a declared option");
              }
              return value;
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      command_(&properties(), "command", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.normalize = [](const std::string& value) {
              return normalized_form_command(value, "radio-group.command");
          };
          declaration.config_eligible = true;
          return declaration;
      }()),
      invalid_(&properties(), "invalid", [] {
          PropertyDeclaration<bool> declaration;
          declaration.invalidation = InvalidationClass::Style;
          declaration.config_eligible = true;
          return declaration;
      }()),
      disabled_(&properties(), "disabled", [] {
          PropertyDeclaration<bool> declaration;
          declaration.invalidation = InvalidationClass::Style;
          declaration.config_eligible = true;
          return declaration;
      }()) {
    declare_interaction_dimension("checked", {"unchecked", "checked"},
                                  "unchecked");
    declare_interaction_dimension("validity", {"valid", "invalid"},
                                  "valid");
    options_.add_observer(
        [this](const nlohmann::json&, const nlohmann::json& next) {
            selection_.replace_options(parse_options(next), value_.get());
            if (selection_.value() != value_.get()) {
                value_.set(selection_.value());
            }
            sync_checked_state();
        });
    value_.add_observer(
        [this](const std::string&, const std::string& next) {
            selection_.select(next);
            sync_checked_state();
        });
    invalid_.add_observer(
        [this](const bool&, const bool&) { sync_invalid_state(); });
    disabled_.add_observer(
        [this](const bool&, const bool&) { sync_disabled_state(); });
    declare_persistence_field(
        PersistenceField{"value", "string", "", Sensitivity::Public,
                         "stable radio option value"});
}

RadioGroup::~RadioGroup() {
    detach_runtime_services();
    alive_.reset();
}

WidgetConfig RadioGroup::radio_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        config.type_name = "RadioGroup";
    }
    if (config.style_role.empty()) {
        config.style_role = "radio";
    }
    config.focusable = true;
    config.activation_command = "form.select_option";
    return config;
}

std::vector<RadioOption>
RadioGroup::parse_options(const nlohmann::json& value) {
    if (!value.is_array()) {
        throw PropertyError("radio-group.options: expected an array");
    }
    if (value.size() > kMaxRadioOptions) {
        throw PropertyError(
            "radio-group.options exceeds the 1024-option bound");
    }
    std::vector<RadioOption> options;
    std::set<std::string> values;
    options.reserve(value.size());
    for (std::size_t index = 0; index < value.size(); ++index) {
        const nlohmann::json& item = value[index];
        if (!item.is_object()) {
            throw PropertyError("radio-group.options[" +
                                std::to_string(index) +
                                "]: expected an object");
        }
        for (auto member = item.begin(); member != item.end(); ++member) {
            if (member.key() != "value" && member.key() != "label" &&
                member.key() != "disabled") {
                throw PropertyError("radio-group.options[" +
                                    std::to_string(index) +
                                    "]: unknown member '" + member.key() +
                                    "'");
            }
        }
        if (!item.contains("value") || !item.at("value").is_string() ||
            !item.contains("label") || !item.at("label").is_string()) {
            throw PropertyError("radio-group.options[" +
                                std::to_string(index) +
                                "]: value and label must be strings");
        }
        RadioOption option;
        option.value = item.at("value").get<std::string>();
        option.label = item.at("label").get<std::string>();
        if (option.value.empty() ||
            option.value.size() > kMaxRadioValueBytes) {
            throw PropertyError("radio-group.options[" +
                                std::to_string(index) +
                                "]: value must contain 1..128 bytes");
        }
        option.label = bounded_label(option.label, "radio-group.options.label");
        if (item.contains("disabled")) {
            if (!item.at("disabled").is_boolean()) {
                throw PropertyError("radio-group.options[" +
                                    std::to_string(index) +
                                    "].disabled: expected a boolean");
            }
            option.disabled = item.at("disabled").get<bool>();
        }
        if (!values.insert(option.value).second) {
            throw PropertyError("radio-group.options: duplicate value '" +
                                option.value + "'");
        }
        options.push_back(std::move(option));
    }
    return options;
}

nlohmann::json RadioGroup::canonical_options(
    const std::vector<RadioOption>& values) {
    nlohmann::json options = nlohmann::json::array();
    for (const RadioOption& value : values) {
        options.push_back({{"value", value.value},
                           {"label", value.label},
                           {"disabled", value.disabled}});
    }
    return options;
}

void RadioGroup::set_options(std::vector<RadioOption> values) {
    options_.set(canonical_options(values));
}

void RadioGroup::sync_checked_state() {
    set_interaction("checked",
                    value_.get().empty() ? "unchecked" : "checked");
}

void RadioGroup::sync_invalid_state() {
    set_interaction("validity", invalid_.get() ? "invalid" : "valid");
}

void RadioGroup::sync_disabled_state() {
    set_enablement(disabled_.get() ? Enablement::DISABLED
                                   : Enablement::ENABLED);
}

commands::CommandResult RadioGroup::dispatch_bound(
    std::string_view next,
    const commands::CommandContext& source_context) {
    if (command_.get().empty()) {
        return commands::CommandResult::completed();
    }
    if (commands_ == nullptr) {
        return commands::CommandResult::failed(
            "radio-group has no command registry");
    }
    commands::CommandContext context;
    context.target = this;
    context.view_id = source_context.view_id;
    context.scope_id = source_context.scope_id;
    context.trace_id = source_context.trace_id;
    return commands_->invoke(command_.get(), {{"value", next}},
                             std::move(context));
}

commands::CommandResult RadioGroup::handle_select(
    const commands::CommandContext& context) {
    if (disabled_.get() || enablement() == Enablement::DISABLED) {
        return commands::CommandResult::failed(
            "radio-group '" + std::string(id()) + "' is disabled");
    }
    if (availability() != Availability::AVAILABLE) {
        return commands::CommandResult::failed(
            "radio-group '" + std::string(id()) + "' is not available");
    }

    const RadioOption* candidate = nullptr;
    if (pointer_option_.has_value() &&
        *pointer_option_ < selection_.options().size()) {
        candidate = &selection_.options()[*pointer_option_];
    } else {
        candidate = selection_.cursor_option();
    }
    pointer_option_.reset();
    if (candidate == nullptr || candidate->disabled) {
        return commands::CommandResult::failed(
            "radio-group '" + std::string(id()) +
            "' has no enabled option to select");
    }
    if (candidate->value == value_.get()) {
        return commands::CommandResult::completed(
            {{"value", candidate->value}, {"changed", false}});
    }

    const std::string previous = value_.get();
    const std::string next = candidate->value;
    commands::CommandResult bound = dispatch_bound(next, context);
    if (!accepted(bound)) {
        const std::string error = result_error(bound);
        if (tree() != nullptr) {
            tree()->diagnose("radio-group '" + std::string(id()) +
                             "' retained its prior value: " + error);
        }
        return commands::CommandResult::failed(error);
    }

    value_.set(next);
    const auto found = std::find_if(
        selection_.options().begin(), selection_.options().end(),
        [&](const RadioOption& option) { return option.value == next; });
    const std::size_t index = static_cast<std::size_t>(
        found - selection_.options().begin());
    emit_event("form.value_changed",
               {{"control", "radio"},
                {"previous", previous},
                {"value", next},
                {"option_index", index},
                {"command", command_.get()},
                {"correlation", bound.correlation_id}});
    return commands::CommandResult::completed(
        {{"value", next},
         {"changed", true},
         {"async", bound.status == commands::CommandStatus::Pending},
         {"correlation", bound.correlation_id}});
}

std::optional<std::size_t> RadioGroup::option_at(Point point) const {
    const Rect content = content_rect();
    if (!content.contains(point)) {
        return std::nullopt;
    }
    const std::int32_t header = label_.get().empty() ? 0 : 1;
    const std::int32_t row = point.y - content.origin.y - header;
    if (row < 0 ||
        row >= static_cast<std::int32_t>(selection_.options().size())) {
        return std::nullopt;
    }
    return static_cast<std::size_t>(row);
}

void RadioGroup::on_mount() {
    if (tree() == nullptr) {
        return;
    }
    commands_ = tree()->command_registry();
    router_ = tree()->router();
    if (commands_ != nullptr) {
        if (!commands_->is_registered("form.select_option")) {
            commands_->register_command("form.select_option",
                                        "Select radio option");
        }
        std::weak_ptr<int> guard = alive_;
        command_handler_ = commands_->add_handler(
            "form.select_option", commands::HandlerTier::WidgetLocal,
            std::string(id()), nullptr,
            [this, guard](const commands::CommandContext& context) {
                if (guard.expired()) {
                    return commands::CommandResult::failed(
                        "radio-group was destroyed before activation");
                }
                return handle_select(context);
            });
    }
    if (router_ != nullptr) {
        std::weak_ptr<int> guard = alive_;
        router_handlers_.push_back(router_->add_handler(
            *this, "input.key.pressed",
            [this, guard](events::EventContext& context) {
                if (guard.expired() || disabled_.get()) {
                    return;
                }
                const std::string key =
                    context.event().payload.value("key", "");
                int delta = 0;
                if (key == "Down" || key == "Right") {
                    delta = 1;
                } else if (key == "Up" || key == "Left") {
                    delta = -1;
                } else {
                    return;
                }
                if (selection_.move_cursor(delta)) {
                    mark_invalidated(InvalidationClass::Paint);
                }
                context.mark_handled();
            }));
        router_handlers_.push_back(router_->add_handler(
            *this, "input.mouse.released",
            [this, guard](events::EventContext& context) {
                if (guard.expired()) {
                    return;
                }
                const Point point{
                    context.event().payload.value("x", 0),
                    context.event().payload.value("y", 0)};
                pointer_option_ = option_at(point);
                if (pointer_option_.has_value() &&
                    selection_.set_cursor(*pointer_option_)) {
                    mark_invalidated(InvalidationClass::Paint);
                }
            }));
    }
    sync_checked_state();
    sync_invalid_state();
    sync_disabled_state();
}

void RadioGroup::on_unmount() { detach_runtime_services(); }

void RadioGroup::detach_runtime_services() {
    if (router_ != nullptr) {
        for (const std::uint64_t handler : router_handlers_) {
            router_->remove_handler(handler);
        }
    }
    router_handlers_.clear();
    if (commands_ != nullptr && command_handler_ != 0) {
        commands_->remove_handler(command_handler_);
    }
    command_handler_ = 0;
    commands_ = nullptr;
    router_ = nullptr;
    pointer_option_.reset();
}

commands::CommandResult RadioGroup::activate(std::string trace_id) {
    if (commands_ == nullptr) {
        return commands::CommandResult::failed(
            "radio-group has no mounted command registry");
    }
    commands::CommandContext context;
    context.target = this;
    context.trace_id = std::move(trace_id);
    return commands_->invoke("form.select_option", nullptr,
                             std::move(context));
}

Size RadioGroup::on_measure(layout::LayoutContext&, Size available) {
    std::uint32_t width = text::text_width(label_.get());
    for (const RadioOption& option : selection_.options()) {
        const std::uint32_t prefix_width =
            text::text_width(status_marker(option)) + 5u;
        width = std::max(width,
                         prefix_width + text::text_width(option.label));
    }
    std::size_t rows = selection_.options().empty() ? 1u
                                                    : selection_.options().size();
    if (!label_.get().empty()) {
        ++rows;
    }
    return Size{
        std::min<std::int32_t>(static_cast<std::int32_t>(width),
                               available.width),
        std::min<std::int32_t>(static_cast<std::int32_t>(rows),
                               available.height)};
}

std::string RadioGroup::status_marker(const RadioOption& option) const {
    std::string marker;
    if (availability() != Availability::AVAILABLE) {
        marker += '?';
    }
    if (invalid_.get()) {
        marker += '!';
    }
    if (disabled_.get() || enablement() == Enablement::DISABLED ||
        option.disabled) {
        marker += '-';
    }
    return marker.empty() ? " " : marker;
}

void RadioGroup::on_paint(Painter& painter) const {
    const Rect content = content_rect();
    if (content.size.width <= 0 || content.size.height <= 0) {
        return;
    }
    painter.fill(content, resolved_style());
    std::int32_t y = content.origin.y;
    if (!label_.get().empty()) {
        painter.write_text(
            Point{content.origin.x, y},
            ellipsize(label_.get(), content.size.width,
                      layout::EllipsisPlacement::End),
            resolved_part_style("label"));
        ++y;
    }
    if (selection_.options().empty() && y < content.bottom()) {
        painter.write_text(Point{content.origin.x, y},
                           ellipsize("(no options)", content.size.width,
                                     layout::EllipsisPlacement::End),
                           resolved_part_style("option"));
        return;
    }
    for (std::size_t index = 0;
         index < selection_.options().size() && y < content.bottom();
         ++index, ++y) {
        const RadioOption& option = selection_.options()[index];
        const bool cursor = pseudo_state("focus") &&
                            selection_.cursor() == index;
        const bool checked = option.value == value_.get();
        const std::string prefix = status_marker(option) +
                                   (cursor ? ">" : " ") +
                                   (checked ? "(*) " : "( ) ");
        const std::string visible_prefix = ellipsize(
            prefix, content.size.width, layout::EllipsisPlacement::End);
        painter.write_text(Point{content.origin.x, y}, visible_prefix,
                           resolved_part_style("indicator"));
        const std::int32_t used =
            static_cast<std::int32_t>(text::text_width(visible_prefix));
        if (used < content.size.width) {
            painter.write_text(
                Point{content.origin.x + used, y},
                ellipsize(option.label, content.size.width - used,
                          layout::EllipsisPlacement::End),
                resolved_part_style("option"));
        }
    }
}

nlohmann::json RadioGroup::inspect() const {
    nlohmann::json out = Widget::inspect();
    nlohmann::json options = nlohmann::json::array();
    for (std::size_t index = 0; index < selection_.options().size(); ++index) {
        const RadioOption& option = selection_.options()[index];
        options.push_back({{"role", "radio"},
                           {"value", option.value},
                           {"label", option.label},
                           {"checked", option.value == value_.get()},
                           {"disabled", disabled_.get() || option.disabled},
                           {"cursor", selection_.cursor() == index}});
    }
    out["radio_group"] = {{"label", label_.get()},
                           {"value", value_.get()},
                           {"command", command_.get()},
                           {"invalid", invalid_.get()},
                           {"disabled", disabled_.get()},
                           {"options", options}};
    out["accessibility"] = {{"role", "radiogroup"},
                            {"name", label_.get()},
                            {"value", value_.get()},
                            {"checked", !value_.get().empty()},
                            {"invalid", invalid_.get()},
                            {"enabled",
                             enablement() == Enablement::ENABLED},
                            {"children", std::move(options)}};
    return out;
}

} // namespace avui::widgets
