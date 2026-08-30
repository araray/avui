// TextInput implementation — file 05 §6.2.3.
#include <avui/widgets/text_input.hpp>

#include <algorithm>
#include <cctype>
#include <limits>
#include <utility>

#include <avui/style/engine.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {
namespace {

std::string truncate_graphemes(std::string_view value, std::size_t count) {
    if (count >= text::grapheme_count(value)) {
        return std::string(value);
    }
    const auto clusters = text::grapheme_clusters(value);
    return count == 0 ? std::string()
                      : std::string(value.substr(
                            0, clusters[count - 1].byte_offset +
                                   clusters[count - 1].byte_length));
}

std::string window_cells(std::string_view value,
                         const std::vector<ClusterSpan>& spans,
                         std::uint32_t start, std::uint32_t width) {
    std::string out;
    std::uint32_t used = 0;
    for (std::size_t i = 0; i < spans.size() && used < width; ++i) {
        if (spans[i].cell < start) {
            continue;
        }
        if (spans[i].cell + spans[i].width > start + width) {
            break;
        }
        while (start + used < spans[i].cell && used < width) {
            out.push_back(' ');
            ++used;
        }
        const std::size_t end =
            i + 1 < spans.size() ? spans[i + 1].byte : value.size();
        out.append(value, spans[i].byte, end - spans[i].byte);
        used += spans[i].width;
    }
    return out;
}

enum class WordKind : std::uint8_t { Space, Word, Punctuation };

WordKind word_kind(std::string_view cluster) {
    const text::DecodeResult decoded = text::decode_one(cluster, 0);
    if (decoded.status != text::DecodeStatus::Ok || decoded.code_point > 0x7F) {
        // Non-ASCII letters, combining clusters, and emoji remain atomic
        // word units; the text engine already supplied grapheme boundaries.
        return WordKind::Word;
    }
    const auto c = static_cast<unsigned char>(decoded.code_point);
    if (std::isspace(c) != 0) {
        return WordKind::Space;
    }
    return std::isalnum(c) != 0 || c == '_' ? WordKind::Word
                                            : WordKind::Punctuation;
}

} // namespace

bool TextValidatorRegistry::add(std::string name, Validator validator,
                                bool overwrite) {
    if (!commands::valid_command_id(name) || !validator) {
        return false;
    }
    const auto found = validators_.find(name);
    if (found != validators_.end() && !overwrite) {
        return false;
    }
    validators_[std::move(name)] = std::move(validator);
    return true;
}

const TextValidatorRegistry::Validator*
TextValidatorRegistry::lookup(std::string_view name) const {
    const auto it = validators_.find(std::string(name));
    return it == validators_.end() ? nullptr : &it->second;
}

std::vector<std::string> TextValidatorRegistry::names() const {
    std::vector<std::string> out;
    out.reserve(validators_.size());
    for (const auto& entry : validators_) {
        out.push_back(entry.first);
    }
    return out;
}

TextInput::TextInput(WidgetConfig config)
    : Widget(input_config(std::move(config))),
      value_(&properties(), "value",
             [this] {
                 PropertyDeclaration<std::string> d;
                 d.invalidation = InvalidationClass::Measure;
                 d.normalize = [this](const std::string& raw) {
                     std::string value = single_line(raw);
                     if (max_length_.get() > 0) {
                         value = truncate_graphemes(
                             value,
                             static_cast<std::size_t>(max_length_.get()));
                     }
                     return value;
                 };
                 d.config_eligible = true;
                 return d;
             }()),
      placeholder_(&properties(), "placeholder",
                   [] {
                       PropertyDeclaration<std::string> d;
                       d.invalidation = InvalidationClass::Measure;
                       d.normalize = [](const std::string& value) {
                           return single_line(value);
                       };
                       d.config_eligible = true;
                       return d;
                   }()),
      read_only_(&properties(), "read_only",
                 [] {
                     PropertyDeclaration<bool> d;
                     d.invalidation = InvalidationClass::Style;
                     d.config_eligible = true;
                     return d;
                 }()),
      password_(
          &properties(), "password",
          [this] {
              PropertyDeclaration<bool> d;
              // Masking changes both intrinsic width and painted content.
              d.invalidation = InvalidationClass::Measure;
              d.normalize = [this](const bool& value) {
                  if (value && value_persistence_declared_) {
                      throw PropertyError(
                          "text-input.password: persisted values cannot become "
                          "password values");
                  }
                  return value;
              };
              d.config_eligible = true;
              return d;
          }()),
      validate_(&properties(), "validate",
                [] {
                    PropertyDeclaration<std::string> d;
                    d.invalidation = InvalidationClass::Semantics;
                    d.normalize = [](const std::string& value) {
                        if (!value.empty() &&
                            !commands::valid_command_id(value)) {
                            throw PropertyError("text-input.validate: expected "
                                                "a namespaced registered "
                                                "validator name");
                        }
                        return value;
                    };
                    d.config_eligible = true;
                    return d;
                }()),
      max_length_(
          &properties(), "max_length",
          [] {
              PropertyDeclaration<std::int64_t> d;
              d.invalidation = InvalidationClass::Measure;
              d.normalize = [](const std::int64_t& value) {
                  if (value < 0) {
                      throw PropertyError(
                          "text-input.max_length: expected a non-negative "
                          "grapheme bound");
                  }
                  return value;
              };
              d.config_eligible = true;
              return d;
          }()),
      mode_(&properties(), "mode", [] {
          PropertyDeclaration<std::string> d;
          d.initial = "uncontrolled";
          d.invalidation = InvalidationClass::Semantics;
          d.normalize = [](const std::string& value) {
              if (value != "controlled" && value != "uncontrolled") {
                  throw PropertyError(
                      "text-input.mode: expected controlled or uncontrolled");
              }
              return value;
          };
          d.config_eligible = true;
          return d;
      }()) {
    declare_interaction_dimension("editing", {"idle", "editing"}, "idle");
    declare_interaction_dimension("invalid", {"valid", "invalid"}, "valid");
    value_.add_observer([this](const std::string&, const std::string& value) {
        clamp_positions();
        keep_cursor_visible();
        if (!applying_edit_ && (validate_.get().empty() || mounted())) {
            validate_candidate(value, true);
        }
    });
    password_.add_observer([this](const bool&, const bool& password) {
        if (password) {
            clear_selection();
        }
        keep_cursor_visible();
    });
    validate_.add_observer([this](const std::string&, const std::string&) {
        if (validate_.get().empty() || mounted()) {
            validate_candidate(value_.get(), true);
        }
    });
    max_length_.add_observer(
        [this](const std::int64_t&, const std::int64_t& next) {
            if (next > 0 &&
                cluster_count(value_.get()) > static_cast<std::size_t>(next)) {
                value_.set(truncate_graphemes(value_.get(),
                                              static_cast<std::size_t>(next)));
            }
        });
    mode_.add_observer([this](const std::string&, const std::string& next) {
        mode_value_ = next == "controlled" ? TextInputMode::Controlled
                                           : TextInputMode::Uncontrolled;
    });
}

TextInput::~TextInput() {
    detach_runtime_services();
    alive_.reset();
}

WidgetConfig TextInput::input_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        config.type_name = "TextInput";
    }
    if (config.style_role.empty()) {
        config.style_role = "text-input";
    }
    config.focusable = true;
    config.activation_command.clear();
    return config;
}

std::string TextInput::single_line(std::string_view raw) {
    // Flatten line endings before sanitization: sanitize deliberately maps
    // CR as a control character, while a single-line editor treats CR, LF,
    // and CRLF as line separators. CRLF becomes one space, not two.
    std::string flattened;
    flattened.reserve(raw.size());
    for (std::size_t i = 0; i < raw.size(); ++i) {
        if (raw[i] == '\r') {
            flattened.push_back(' ');
            if (i + 1 < raw.size() && raw[i + 1] == '\n') {
                ++i;
            }
        } else if (raw[i] == '\n') {
            flattened.push_back(' ');
        } else {
            flattened.push_back(raw[i]);
        }
    }
    return text::sanitize(flattened);
}

std::string TextInput::command_error(std::string_view action,
                                     std::string_view detail) {
    return "text-input." + std::string(action) + ": " + std::string(detail);
}

void TextInput::set_mode(TextInputMode mode) {
    mode_.set(mode == TextInputMode::Controlled ? "controlled"
                                                : "uncontrolled");
}

std::size_t TextInput::cluster_count(std::string_view value) const {
    return text::grapheme_count(value);
}

std::size_t TextInput::byte_at(std::string_view value,
                               text::GraphemeIndex index) const {
    const auto result = text::grapheme_to_byte(value, index);
    return result.ok() ? result.index.value() : value.size();
}

std::pair<text::GraphemeIndex, text::GraphemeIndex>
TextInput::selection() const {
    if (!selection_anchor_.has_value()) {
        return {cursor_, cursor_};
    }
    return selection_anchor_->value() <= cursor_.value()
               ? std::make_pair(*selection_anchor_, cursor_)
               : std::make_pair(cursor_, *selection_anchor_);
}

bool TextInput::has_selection() const {
    const auto range = selection();
    return range.first != range.second;
}

void TextInput::set_cursor(text::GraphemeIndex next, bool extend) {
    const std::size_t count = cluster_count(value_.get());
    const text::GraphemeIndex clamped{std::min(next.value(), count)};
    if (extend && !selection_anchor_.has_value()) {
        selection_anchor_ = cursor_;
    } else if (!extend) {
        selection_anchor_.reset();
    }
    if (cursor_ == clamped && (!extend || selection_anchor_ == cursor_)) {
        return;
    }
    cursor_ = clamped;
    if (selection_anchor_ == cursor_) {
        selection_anchor_.reset();
    }
    keep_cursor_visible();
    mark_invalidated(InvalidationClass::Paint);
}

void TextInput::select_all() {
    selection_anchor_ = text::GraphemeIndex{0};
    cursor_ = text::GraphemeIndex{cluster_count(value_.get())};
    keep_cursor_visible();
    mark_invalidated(InvalidationClass::Paint);
}

void TextInput::clear_selection() {
    if (!selection_anchor_.has_value()) {
        return;
    }
    selection_anchor_.reset();
    mark_invalidated(InvalidationClass::Paint);
}

void TextInput::clamp_positions() {
    const std::size_t count = cluster_count(value_.get());
    cursor_ = text::GraphemeIndex{std::min(cursor_.value(), count)};
    if (selection_anchor_.has_value()) {
        *selection_anchor_ =
            text::GraphemeIndex{std::min(selection_anchor_->value(), count)};
        if (*selection_anchor_ == cursor_) {
            selection_anchor_.reset();
        }
    }
}

std::string TextInput::display_value() const {
    if (!password_.get()) {
        return value_.get();
    }
    const style::GlyphSet* glyphs = nullptr;
    if (tree() != nullptr && tree()->style_engine() != nullptr) {
        glyphs = &tree()->style_engine()->glyphs();
    }
    const std::string mask = glyphs != nullptr ? glyphs->password_mask : "*";
    std::string out;
    for (std::size_t i = 0; i < cluster_count(value_.get()); ++i) {
        out += mask;
    }
    return out;
}

std::uint32_t TextInput::cell_at(text::GraphemeIndex index) const {
    const std::string display = display_value();
    const auto result = text::grapheme_to_cell(display, index);
    return result.ok() ? static_cast<std::uint32_t>(result.index.value())
                       : text::text_width(display);
}

text::GraphemeIndex TextInput::grapheme_at_cell(std::uint32_t cell) const {
    const std::string display = display_value();
    const auto result = text::cell_to_grapheme(display, text::CellIndex{cell});
    if (result.ok()) {
        return result.index;
    }
    const auto spans = cluster_spans(display, {});
    for (std::size_t i = 0; i < spans.size(); ++i) {
        if (cell <= spans[i].cell + spans[i].width / 2) {
            return text::GraphemeIndex{i};
        }
    }
    return text::GraphemeIndex{spans.size()};
}

void TextInput::keep_cursor_visible() {
    const std::uint32_t cell = cell_at(cursor_);
    const std::uint32_t width = static_cast<std::uint32_t>(
        std::max<std::int32_t>(0, content_rect().size.width));
    if (width == 0) {
        return;
    }
    if (cell < scroll_cell_) {
        scroll_cell_ = cell;
    } else if (cell >= scroll_cell_ + width) {
        scroll_cell_ = cell - width + 1;
    }
    const std::uint32_t total = text::text_width(display_value());
    const std::uint32_t max_start = total >= width ? total - width + 1 : 0;
    scroll_cell_ = std::min(scroll_cell_, max_start);
}

bool TextInput::editable(std::string& reason) const {
    if (read_only_.get()) {
        reason = command_error("edit", "value is read-only");
        return false;
    }
    if (enablement() == Enablement::DISABLED) {
        reason = command_error("edit", "widget is disabled");
        return false;
    }
    if (availability() != Availability::AVAILABLE) {
        reason = command_error("edit", "widget is unavailable");
        return false;
    }
    return true;
}

bool TextInput::replace_selection(std::string replacement, bool user_edit) {
    const auto range = selection();
    std::string normalized = single_line(replacement);
    const std::size_t existing = cluster_count(value_.get());
    const std::size_t selected = range.second.value() - range.first.value();
    if (max_length_.get() > 0) {
        const std::size_t limit = static_cast<std::size_t>(max_length_.get());
        const std::size_t room =
            limit > existing - selected ? limit - (existing - selected) : 0;
        normalized = truncate_graphemes(normalized, room);
    }
    const std::size_t begin = byte_at(value_.get(), range.first);
    const std::size_t end = byte_at(value_.get(), range.second);
    std::string candidate =
        value_.get().substr(0, begin) + normalized + value_.get().substr(end);
    const text::GraphemeIndex next{range.first.value() +
                                   cluster_count(normalized)};
    validate_candidate(candidate, true);

    if (candidate == value_.get()) {
        if (mode_value_ == TextInputMode::Uncontrolled) {
            cursor_ = next;
            selection_anchor_.reset();
            keep_cursor_visible();
            mark_invalidated(InvalidationClass::Paint);
        }
        return false;
    }

    if (mode_value_ == TextInputMode::Uncontrolled) {
        applying_edit_ = true;
        value_.set(candidate);
        applying_edit_ = false;
        cursor_ = next;
        selection_anchor_.reset();
        keep_cursor_visible();
    }
    if (user_edit) {
        nlohmann::json payload = safe_text_payload(candidate);
        payload["controlled"] = mode_value_ == TextInputMode::Controlled;
        emit_event("text.changed", std::move(payload));
    }
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

bool TextInput::apply_replacement(std::string replacement, bool user_edit) {
    std::string reason;
    if (!editable(reason)) {
        diagnose(reason);
        return false;
    }
    return replace_selection(std::move(replacement), user_edit);
}

bool TextInput::insert(std::string inserted) {
    return apply_replacement(std::move(inserted));
}

bool TextInput::erase_backward() {
    std::string reason;
    if (!editable(reason)) {
        diagnose(reason);
        return false;
    }
    if (!has_selection()) {
        if (cursor_.value() == 0) {
            return false;
        }
        selection_anchor_ = text::GraphemeIndex{cursor_.value() - 1};
    }
    return replace_selection("");
}

bool TextInput::erase_forward() {
    std::string reason;
    if (!editable(reason)) {
        diagnose(reason);
        return false;
    }
    if (!has_selection()) {
        if (cursor_.value() >= cluster_count(value_.get())) {
            return false;
        }
        selection_anchor_ = text::GraphemeIndex{cursor_.value() + 1};
    }
    return replace_selection("");
}

bool TextInput::move_cursor(int delta, bool extend) {
    const std::int64_t current = static_cast<std::int64_t>(cursor_.value());
    const std::int64_t count =
        static_cast<std::int64_t>(cluster_count(value_.get()));
    const std::int64_t next =
        std::clamp<std::int64_t>(current + delta, 0, count);
    if (next == current && !extend) {
        clear_selection();
        return false;
    }
    set_cursor(text::GraphemeIndex{static_cast<std::size_t>(next)}, extend);
    return true;
}

text::GraphemeIndex TextInput::word_boundary(bool forward) const {
    const auto clusters = text::grapheme_clusters(value_.get());
    const auto cluster_at = [this, &clusters](std::size_t index) {
        const std::size_t begin = clusters[index].byte_offset;
        return std::string_view(value_.get())
            .substr(begin, clusters[index].byte_length);
    };
    std::size_t index = std::min(cursor_.value(), clusters.size());
    if (forward) {
        if (index == clusters.size()) {
            return text::GraphemeIndex{index};
        }
        const WordKind current = word_kind(cluster_at(index));
        while (index < clusters.size() &&
               word_kind(cluster_at(index)) == current) {
            ++index;
        }
        while (index < clusters.size() &&
               word_kind(cluster_at(index)) == WordKind::Space) {
            ++index;
        }
    } else {
        while (index > 0 &&
               word_kind(cluster_at(index - 1)) == WordKind::Space) {
            --index;
        }
        if (index > 0) {
            const WordKind previous = word_kind(cluster_at(index - 1));
            while (index > 0 && word_kind(cluster_at(index - 1)) == previous) {
                --index;
            }
        }
    }
    return text::GraphemeIndex{index};
}

bool TextInput::move_word_backward(bool extend) {
    const text::GraphemeIndex target = word_boundary(false);
    if (target == cursor_) {
        return false;
    }
    set_cursor(target, extend);
    return true;
}

bool TextInput::move_word_forward(bool extend) {
    const text::GraphemeIndex target = word_boundary(true);
    if (target == cursor_) {
        return false;
    }
    set_cursor(target, extend);
    return true;
}

bool TextInput::move_home(bool extend) {
    set_cursor(text::GraphemeIndex{0}, extend);
    return true;
}

bool TextInput::move_end(bool extend) {
    set_cursor(text::GraphemeIndex{cluster_count(value_.get())}, extend);
    return true;
}

bool TextInput::copy_selection() {
    if (enablement() == Enablement::DISABLED ||
        availability() != Availability::AVAILABLE) {
        diagnose(command_error("copy", "widget is unavailable"));
        return false;
    }
    if (password_.get()) {
        diagnose(command_error("copy", "password values cannot be copied"));
        return false;
    }
    if (!has_selection() || clipboard_ == nullptr) {
        diagnose(command_error("copy", clipboard_ == nullptr
                                           ? "clipboard is unavailable"
                                           : "selection is empty"));
        return false;
    }
    const auto range = selection();
    const std::size_t begin = byte_at(value_.get(), range.first);
    const std::size_t end = byte_at(value_.get(), range.second);
    if (!clipboard_->write(
            std::string_view(value_.get()).substr(begin, end - begin))) {
        diagnose(command_error("copy", "clipboard write failed"));
        return false;
    }
    return true;
}

bool TextInput::cut_selection() {
    std::string reason;
    if (!editable(reason)) {
        diagnose(reason);
        return false;
    }
    if (!copy_selection()) {
        return false;
    }
    return apply_replacement("");
}

bool TextInput::paste_clipboard() {
    if (clipboard_ == nullptr) {
        diagnose(command_error("paste", "clipboard is unavailable"));
        return false;
    }
    std::optional<std::string> text = clipboard_->read();
    if (!text.has_value()) {
        diagnose(command_error("paste", "clipboard read failed"));
        return false;
    }
    return insert(std::move(*text));
}

bool TextInput::validate_candidate(std::string_view candidate, bool announce) {
    if (validate_.get().empty()) {
        set_invalid(false);
        return true;
    }
    const TextValidatorRegistry::Validator* validator =
        validators_ != nullptr ? validators_->lookup(validate_.get()) : nullptr;
    std::optional<std::string> error;
    if (validator == nullptr) {
        error = "validator '" + validate_.get() + "' is not registered";
    } else {
        const TextValidatorRegistry::Validator selected = *validator;
        try {
            error = selected(candidate);
        } catch (const std::exception& ex) {
            error = "validator '" + validate_.get() + "' failed: " + ex.what();
        } catch (...) {
            error = "validator '" + validate_.get() + "' failed";
        }
    }
    if (!error.has_value()) {
        set_invalid(false);
        return true;
    }
    ++validation_failures_;
    // A validator may echo its candidate or exception input. Password
    // diagnostics therefore use a fixed message rather than attempting a
    // best-effort substring scrub.
    std::string safe =
        password_.get() ? "value did not pass validation" : single_line(*error);
    safe = ellipsize(safe, 256, layout::EllipsisPlacement::End);
    set_invalid(true, safe);
    if (announce && mounted()) {
        emit_event("text.validation_failed",
                   {{"validator", validate_.get()}, {"diagnostic", safe}});
    }
    return false;
}

void TextInput::set_invalid(bool invalid, std::string message) {
    if (invalid_ == invalid && validation_message_ == message) {
        return;
    }
    invalid_ = invalid;
    validation_message_ = std::move(message);
    set_interaction("invalid", invalid ? "invalid" : "valid");
    mark_invalidated(InvalidationClass::Semantics);
}

nlohmann::json TextInput::safe_text_payload(std::string_view candidate) const {
    if (password_.get()) {
        return {{"password", true},
                {"grapheme_length", text::grapheme_count(candidate)}};
    }
    return {{"value", std::string(candidate)}, {"password", false}};
}

bool TextInput::submit() {
    if (enablement() == Enablement::DISABLED ||
        availability() != Availability::AVAILABLE) {
        diagnose(command_error("submit", "widget is unavailable"));
        return false;
    }
    if (!validate_candidate(value_.get(), true)) {
        return false;
    }
    emit_event("text.submitted", safe_text_payload(value_.get()));
    return true;
}

void TextInput::declare_value_persistence(Sensitivity sensitivity) {
    if (password_.get()) {
        throw WidgetError(
            "text-input.persistence: password values are never persisted");
    }
    if (value_persistence_declared_) {
        throw WidgetError(
            "text-input.persistence: value persistence already declared");
    }
    declare_persistence_field(
        PersistenceField{"value", "string", value_.get(), sensitivity, {}});
    value_persistence_declared_ = true;
}

void TextInput::diagnose(std::string message) const {
    if (tree() != nullptr) {
        tree()->diagnose(std::move(message));
    }
}

void TextInput::register_commands() {
    if (commands_ == nullptr) {
        return;
    }
    const auto ensure = [this](std::string id, std::string title,
                               std::vector<commands::ArgField> schema = {}) {
        if (!commands_->is_registered(id)) {
            commands_->register_command(std::move(id), std::move(title),
                                        std::move(schema));
        }
    };
    ensure("text.insert", "Insert text",
           {{"text", commands::ArgKind::String, true, true}});
    ensure("text.delete", "Delete text",
           {{"direction", commands::ArgKind::String, true}});
    ensure("text.move_cursor", "Move text cursor",
           {{"delta", commands::ArgKind::Integer, true},
            {"extend", commands::ArgKind::Boolean, false}});
    ensure("text.select", "Select text",
           {{"mode", commands::ArgKind::String, true}});
    ensure("text.copy", "Copy text");
    ensure("text.cut", "Cut text");
    ensure("text.paste", "Paste text",
           {{"text", commands::ArgKind::String, false, true},
            {"bracketed", commands::ArgKind::Boolean, false},
            {"truncated", commands::ArgKind::Boolean, false},
            {"size", commands::ArgKind::Integer, false}});
    ensure("text.submit", "Submit text");

    std::weak_ptr<int> guard = alive_;
    const auto add = [this,
                      guard](std::string id, commands::CommandHandler handler,
                             commands::EnabledPredicate enabled = nullptr) {
        commands::EnabledPredicate guarded_enabled;
        if (enabled) {
            guarded_enabled = [guard, enabled = std::move(enabled)](
                                  const commands::CommandContext& context) {
                return !guard.expired() && enabled(context);
            };
        }
        command_handlers_.push_back(commands_->add_handler(
            std::move(id), commands::HandlerTier::WidgetLocal,
            std::string(this->id()), std::move(guarded_enabled),
            [guard, handler = std::move(handler)](
                const commands::CommandContext& context) {
                if (guard.expired()) {
                    return commands::CommandResult::failed(
                        "text input was destroyed");
                }
                return handler(context);
            }));
    };
    const auto result = [](bool ok, std::string error) {
        return ok ? commands::CommandResult::completed()
                  : commands::CommandResult::failed(std::move(error));
    };
    const auto can_edit = [this](const commands::CommandContext&) {
        std::string reason;
        return editable(reason);
    };
    const auto can_copy = [this](const commands::CommandContext&) {
        return enablement() == Enablement::ENABLED &&
               availability() == Availability::AVAILABLE && !password_.get() &&
               has_selection() && clipboard_ != nullptr;
    };
    add(
        "text.insert",
        [this, result](const commands::CommandContext& c) {
            return result(insert(c.args.value("text", "")),
                          command_error("insert", "edit rejected"));
        },
        can_edit);
    add(
        "text.delete",
        [this, result](const commands::CommandContext& c) {
            const std::string direction = c.args.value("direction", "backward");
            if (direction != "backward" && direction != "forward") {
                return commands::CommandResult::failed(command_error(
                    "delete", "direction must be backward or forward"));
            }
            const bool ok =
                direction == "forward" ? erase_forward() : erase_backward();
            return result(ok, command_error("delete", "nothing deleted"));
        },
        can_edit);
    add("text.move_cursor", [this](const commands::CommandContext& c) {
        const std::int64_t requested = c.args.value<std::int64_t>("delta", 0);
        const int delta = static_cast<int>(
            std::clamp<std::int64_t>(requested, std::numeric_limits<int>::min(),
                                     std::numeric_limits<int>::max()));
        move_cursor(delta, c.args.value("extend", false));
        return commands::CommandResult::completed();
    });
    add("text.select", [this](const commands::CommandContext& c) {
        const std::string mode = c.args.value("mode", "");
        if (mode == "all") {
            select_all();
        } else if (mode == "none") {
            clear_selection();
        } else {
            return commands::CommandResult::failed(
                command_error("select", "mode must be all or none"));
        }
        return commands::CommandResult::completed();
    });
    add(
        "text.copy",
        [this, result](const commands::CommandContext&) {
            return result(copy_selection(),
                          command_error("copy", "copy failed"));
        },
        can_copy);
    add(
        "text.cut",
        [this, result](const commands::CommandContext&) {
            return result(cut_selection(), command_error("cut", "cut failed"));
        },
        [this](const commands::CommandContext&) {
            std::string reason;
            return editable(reason) && !password_.get() && has_selection() &&
                   clipboard_ != nullptr;
        });
    add(
        "text.paste",
        [this, result](const commands::CommandContext& c) {
            const bool ok = c.args.contains("text")
                                ? insert(c.args.at("text").get<std::string>())
                                : paste_clipboard();
            return result(ok, command_error("paste", "paste failed"));
        },
        [this](const commands::CommandContext& context) {
            std::string reason;
            return editable(reason) &&
                   (context.args.contains("text") || clipboard_ != nullptr);
        });
    add(
        "text.submit",
        [this, result](const commands::CommandContext&) {
            return result(submit(),
                          command_error("submit", "validation failed"));
        },
        [this](const commands::CommandContext&) {
            return enablement() == Enablement::ENABLED &&
                   availability() == Availability::AVAILABLE;
        });
}

void TextInput::register_input_handlers() {
    if (router_ == nullptr) {
        return;
    }
    std::weak_ptr<int> guard = alive_;
    router_handlers_.push_back(router_->add_handler(
        *this, "input.text", [this, guard](events::EventContext& context) {
            if (!guard.expired()) {
                set_interaction("editing", "editing");
                context.dispatch_command(
                    "text.insert",
                    {{"text", context.event().payload.value("text", "")}});
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.paste", [this, guard](events::EventContext& context) {
            if (!guard.expired()) {
                set_interaction("editing", "editing");
                context.dispatch_command(
                    "text.paste",
                    {{"text", context.event().payload.value("text", "")}});
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.key.pressed",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::string key = context.event().payload.value("key", "");
            bool handled = true;
            if (key == "Left" || key == "Shift+Left") {
                context.dispatch_command(
                    "text.move_cursor",
                    {{"delta", -1}, {"extend", key == "Shift+Left"}});
            } else if (key == "Right" || key == "Shift+Right") {
                context.dispatch_command(
                    "text.move_cursor",
                    {{"delta", 1}, {"extend", key == "Shift+Right"}});
            } else if (key == "Ctrl+Left" || key == "Ctrl+Shift+Left") {
                const text::GraphemeIndex target = word_boundary(false);
                context.dispatch_command(
                    "text.move_cursor",
                    {{"delta", static_cast<std::int64_t>(target.value()) -
                                   static_cast<std::int64_t>(cursor().value())},
                     {"extend", key == "Ctrl+Shift+Left"}});
            } else if (key == "Ctrl+Right" || key == "Ctrl+Shift+Right") {
                const text::GraphemeIndex target = word_boundary(true);
                context.dispatch_command(
                    "text.move_cursor",
                    {{"delta", static_cast<std::int64_t>(target.value()) -
                                   static_cast<std::int64_t>(cursor().value())},
                     {"extend", key == "Ctrl+Shift+Right"}});
            } else if (key == "Home" || key == "Shift+Home") {
                context.dispatch_command(
                    "text.move_cursor",
                    {{"delta", -static_cast<std::int64_t>(cursor().value())},
                     {"extend", key == "Shift+Home"}});
            } else if (key == "End" || key == "Shift+End") {
                context.dispatch_command(
                    "text.move_cursor",
                    {{"delta",
                      static_cast<std::int64_t>(text::grapheme_count(value()))},
                     {"extend", key == "Shift+End"}});
            } else if (key == "Backspace") {
                context.dispatch_command("text.delete",
                                         {{"direction", "backward"}});
            } else if (key == "Delete") {
                context.dispatch_command("text.delete",
                                         {{"direction", "forward"}});
            } else if (key == "Ctrl+A") {
                context.dispatch_command("text.select", {{"mode", "all"}});
            } else if (key == "Ctrl+C") {
                // Agent-profile precedence (AVUI-AGT-016): a real selection
                // owns the copy chord and is cleared afterward. With no
                // selection this widget must not swallow Ctrl+C; the
                // application interrupt binding resolves next.
                if (has_selection()) {
                    context.dispatch_command("text.copy");
                    clear_selection();
                } else {
                    handled = false;
                }
            } else if (key == "Ctrl+X") {
                context.dispatch_command("text.cut");
            } else if (key == "Ctrl+V") {
                context.dispatch_command("text.paste",
                                         nlohmann::json::object());
            } else if (key == "Enter") {
                context.dispatch_command("text.submit");
            } else {
                handled = false;
            }
            if (handled) {
                set_interaction("editing", "editing");
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.pressed",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            pointer_selecting_ = true;
            const int x = context.event().payload.value("x", 0);
            const std::uint32_t cell =
                scroll_cell_ + static_cast<std::uint32_t>(
                                   std::max(0, x - content_rect().origin.x));
            set_cursor(grapheme_at_cell(cell), false);
            selection_anchor_ = cursor_;
            set_interaction("editing", "editing");
            context.mark_handled();
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.moved",
        [this, guard](events::EventContext& context) {
            if (guard.expired() || !pointer_selecting_) {
                return;
            }
            const int x = context.event().payload.value("x", 0);
            const std::uint32_t cell =
                scroll_cell_ + static_cast<std::uint32_t>(
                                   std::max(0, x - content_rect().origin.x));
            set_cursor(grapheme_at_cell(cell), true);
            context.mark_handled();
        }));
    router_handlers_.push_back(
        router_->add_handler(*this, "input.mouse.released",
                             [this, guard](events::EventContext& context) {
                                 if (!guard.expired()) {
                                     pointer_selecting_ = false;
                                     if (selection_anchor_ == cursor_) {
                                         selection_anchor_.reset();
                                     }
                                     context.mark_handled();
                                 }
                             }));
    router_handlers_.push_back(router_->add_handler(
        *this, "focus.in", [this, guard](events::EventContext&) {
            if (!guard.expired()) {
                set_interaction("editing", "editing");
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "focus.out", [this, guard](events::EventContext&) {
            if (!guard.expired()) {
                pointer_selecting_ = false;
                set_interaction("editing", "idle");
            }
        }));
}

void TextInput::on_mount() {
    commands_ = tree() != nullptr ? tree()->command_registry() : nullptr;
    router_ = tree() != nullptr ? tree()->router() : nullptr;
    validators_ =
        tree() != nullptr ? tree()->text_validator_registry() : nullptr;
    clipboard_ = tree() != nullptr ? tree()->clipboard_service() : nullptr;
    register_commands();
    register_input_handlers();
    validate_candidate(value_.get(), true);
}

void TextInput::on_unmount() { detach_runtime_services(); }

void TextInput::detach_runtime_services() {
    if (commands_ != nullptr) {
        for (const std::uint64_t id : command_handlers_) {
            commands_->remove_handler(id);
        }
    }
    if (router_ != nullptr) {
        for (const std::uint64_t id : router_handlers_) {
            router_->remove_handler(id);
        }
    }
    command_handlers_.clear();
    router_handlers_.clear();
    commands_ = nullptr;
    router_ = nullptr;
    validators_ = nullptr;
    clipboard_ = nullptr;
    pointer_selecting_ = false;
    set_interaction("editing", "idle");
}

Size TextInput::on_measure(layout::LayoutContext&, Size available) {
    const std::string display =
        value_.get().empty() ? placeholder_.get() : display_value();
    const std::int32_t width = std::max<std::int32_t>(
        1, static_cast<std::int32_t>(text::text_width(display)));
    return Size{std::min(width, available.width), available.height > 0 ? 1 : 0};
}

void TextInput::on_arrange(layout::LayoutContext&, Rect) {
    keep_cursor_visible();
}

void TextInput::on_paint(Painter& painter) const {
    const Rect content = content_rect();
    if (content.size.width <= 0 || content.size.height <= 0) {
        return;
    }
    Style base = resolved_style();
    if (read_only_.get()) {
        base.attrs = base.attrs.with(Attr::Dim);
    }
    if (invalid_) {
        Style invalid_style = resolved_part_style("invalid");
        invalid_style.attrs = invalid_style.attrs.with(Attr::Reverse);
        base = base.merge(invalid_style);
    }
    painter.fill(content, base);

    if (value_.get().empty() && !placeholder_.get().empty()) {
        const std::string display =
            ellipsize(placeholder_.get(), content.size.width,
                      layout::EllipsisPlacement::End);
        Style placeholder_style = resolved_part_style("placeholder");
        placeholder_style.attrs = placeholder_style.attrs.with(Attr::Dim);
        painter.write_text(content.origin, display, placeholder_style);
        return;
    }

    const std::string display = display_value();
    const std::vector<ClusterSpan> spans = cluster_spans(display, {});
    painter.write_text(
        content.origin,
        window_cells(display, spans, scroll_cell_,
                     static_cast<std::uint32_t>(content.size.width)),
        base);

    if (!has_selection()) {
        return;
    }
    const auto range = selection();
    Style selection_style = resolved_part_style("selection");
    selection_style.attrs = selection_style.attrs.with(Attr::Reverse);
    for (std::size_t i = range.first.value();
         i < range.second.value() && i < spans.size(); ++i) {
        if (spans[i].cell < scroll_cell_ ||
            spans[i].cell + spans[i].width >
                scroll_cell_ + static_cast<std::uint32_t>(content.size.width)) {
            continue;
        }
        const std::size_t end =
            i + 1 < spans.size() ? spans[i + 1].byte : display.size();
        painter.write_text(
            Point{content.origin.x +
                      static_cast<std::int32_t>(spans[i].cell - scroll_cell_),
                  content.origin.y},
            std::string_view(display).substr(spans[i].byte,
                                             end - spans[i].byte),
            selection_style);
    }
}

std::optional<Cursor> TextInput::on_cursor_request() const {
    if (read_only_.get() || enablement() == Enablement::DISABLED ||
        availability() != Availability::AVAILABLE || content_rect().empty()) {
        return std::nullopt;
    }
    const std::uint32_t cell = cell_at(cursor_);
    if (cell < scroll_cell_ ||
        cell >= scroll_cell_ +
                    static_cast<std::uint32_t>(content_rect().size.width)) {
        return std::nullopt;
    }
    return Cursor{Point{content_rect().origin.x +
                            static_cast<std::int32_t>(cell - scroll_cell_),
                        content_rect().origin.y},
                  CursorShape::Bar, true, false};
}

nlohmann::json TextInput::inspect() const {
    nlohmann::json out = Widget::inspect();
    const auto range = selection();
    out["accessibility"] = {
        {"role", "textbox"},
        {"password", password_.get()},
        {"value", password_.get() ? nlohmann::json(nullptr)
                                  : nlohmann::json(value_.get())},
        {"description", invalid_ ? nlohmann::json(validation_message_)
                                 : nlohmann::json(nullptr)},
    };
    out["text_input"] = {
        {"value", password_.get() ? nlohmann::json(nullptr)
                                  : nlohmann::json(value_.get())},
        {"grapheme_length", cluster_count(value_.get())},
        {"placeholder", placeholder_.get()},
        {"read_only", read_only_.get()},
        {"password", password_.get()},
        {"validate", validate_.get()},
        {"max_length", max_length_.get()},
        {"mode", mode_.get()},
        {"cursor_grapheme", cursor_.value()},
        {"selection_start", range.first.value()},
        {"selection_end", range.second.value()},
        {"scroll_cell", scroll_cell_},
        {"invalid", invalid_},
        {"validation_message", invalid_ ? nlohmann::json(validation_message_)
                                        : nlohmann::json(nullptr)},
        {"validation_failures", validation_failures_},
    };
    return out;
}

} // namespace avui::widgets
