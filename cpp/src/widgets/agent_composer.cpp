#include <avui/widgets/agent_composer.hpp>

#include <algorithm>
#include <cctype>
#include <limits>
#include <stdexcept>
#include <thread>
#include <utility>

#include <avui/data/transforms.hpp>
#include <avui/runtime/queue.hpp>
#include <avui/runtime/session.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/utf8.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaximumTemplateBytes = std::size_t{1} << 20;
constexpr std::size_t kMaximumTemplateParameters = 128;
constexpr std::size_t kMaximumCompletionTextBytes = 16u << 10;
constexpr std::size_t kMaximumCompletionDetailBytes = 4u << 10;

std::string composer_error(std::string_view operation,
                           std::string_view detail) {
    return "agent-composer." + std::string(operation) + ": " +
           std::string(detail);
}

bool valid_name(std::string_view value) {
    if (value.empty() || value.size() > 128 ||
        !(std::isalpha(static_cast<unsigned char>(value.front())) ||
          value.front() == '_')) {
        return false;
    }
    return std::all_of(value.begin() + 1, value.end(), [](char item) {
        const auto byte = static_cast<unsigned char>(item);
        return std::isalnum(byte) || item == '_' || item == '-' || item == '.';
    });
}

std::string parameter_text(const nlohmann::json& value, bool& ok) {
    ok = true;
    if (value.is_string()) {
        return value.get<std::string>();
    }
    if (value.is_boolean()) {
        return value.get<bool>() ? "true" : "false";
    }
    if (value.is_number_integer()) {
        return std::to_string(value.get<std::int64_t>());
    }
    if (value.is_number_unsigned()) {
        return std::to_string(value.get<std::uint64_t>());
    }
    if (value.is_number_float()) {
        return value.dump();
    }
    ok = false;
    return {};
}

PropertyDeclaration<std::int64_t> bounded_integer(std::int64_t initial,
                                                  std::int64_t minimum,
                                                  std::int64_t maximum,
                                                  std::string label) {
    PropertyDeclaration<std::int64_t> declaration;
    declaration.initial = initial;
    declaration.invalidation = InvalidationClass::Semantics;
    declaration.config_eligible = true;
    declaration.normalize = [minimum, maximum,
                             label = std::move(label)](std::int64_t value) {
        if (value < minimum || value > maximum) {
            throw PropertyError(label + " must be in [" +
                                std::to_string(minimum) + ", " +
                                std::to_string(maximum) + "]");
        }
        return value;
    };
    return declaration;
}

PropertyDeclaration<std::string> registered_name(std::string initial,
                                                 std::string label) {
    PropertyDeclaration<std::string> declaration;
    declaration.initial = std::move(initial);
    declaration.invalidation = InvalidationClass::Semantics;
    declaration.config_eligible = true;
    declaration.normalize = [label =
                                 std::move(label)](const std::string& value) {
        if (!value.empty() && !valid_name(value)) {
            throw PropertyError(label + " must be empty or a stable name");
        }
        return value;
    };
    return declaration;
}

PropertyDeclaration<bool> boolean_property(bool initial) {
    PropertyDeclaration<bool> declaration;
    declaration.initial = initial;
    declaration.invalidation = InvalidationClass::Semantics;
    declaration.config_eligible = true;
    return declaration;
}

std::size_t codepoint_count(std::string_view value) {
    return text::decode_to_utf32(value).size();
}

} // namespace

bool PromptTemplateRegistry::add(PromptTemplateAsset asset,
                                 std::string* error) {
    const auto fail = [error](std::string detail) {
        if (error != nullptr) {
            *error = std::move(detail);
        }
        return false;
    };
    if (!valid_name(asset.name)) {
        return fail("prompt-template.name: expected a stable name");
    }
    if (asset.text.size() > kMaximumTemplateBytes) {
        return fail("prompt-template.text: asset exceeds 1 MiB");
    }
    if (asset.parameters.size() > kMaximumTemplateParameters) {
        return fail("prompt-template.parameters: too many parameters");
    }
    std::set<std::string> unique;
    for (const std::string& parameter : asset.parameters) {
        if (!valid_name(parameter) || !unique.insert(parameter).second) {
            return fail(
                "prompt-template.parameters: invalid or duplicate name '" +
                parameter + "'");
        }
    }
    if (assets_.count(asset.name) != 0) {
        return fail("prompt-template.duplicate: '" + asset.name + "'");
    }
    assets_.emplace(asset.name, std::move(asset));
    return true;
}

bool PromptTemplateRegistry::remove(std::string_view name) {
    return assets_.erase(std::string(name)) != 0;
}

const PromptTemplateAsset*
PromptTemplateRegistry::lookup(std::string_view name) const {
    const auto found = assets_.find(name);
    return found == assets_.end() ? nullptr : &found->second;
}

std::optional<std::string>
PromptTemplateRegistry::expand(std::string_view name,
                               const nlohmann::json& parameters,
                               std::string* error) const {
    const auto fail =
        [error](std::string detail) -> std::optional<std::string> {
        if (error != nullptr) {
            *error = std::move(detail);
        }
        return std::nullopt;
    };
    const PromptTemplateAsset* asset = lookup(name);
    if (asset == nullptr) {
        return fail("prompt-template.unknown: no asset named '" +
                    std::string(name) + "'");
    }
    if (!parameters.is_object()) {
        return fail("prompt-template.parameters: expected an object");
    }
    std::set<std::string> declared(asset->parameters.begin(),
                                   asset->parameters.end());
    for (auto member = parameters.begin(); member != parameters.end();
         ++member) {
        if (declared.count(member.key()) == 0) {
            return fail("prompt-template.parameters: unknown parameter '" +
                        member.key() + "'");
        }
    }
    std::string expanded = asset->text;
    for (const std::string& parameter : asset->parameters) {
        const auto value = parameters.find(parameter);
        if (value == parameters.end()) {
            return fail("prompt-template.parameters: missing parameter '" +
                        parameter + "'");
        }
        bool ok = false;
        const std::string replacement = parameter_text(*value, ok);
        if (!ok) {
            return fail("prompt-template.parameters: parameter '" + parameter +
                        "' must be scalar");
        }
        const std::string marker = "{{" + parameter + "}}";
        std::size_t position = 0;
        while ((position = expanded.find(marker, position)) !=
               std::string::npos) {
            if (expanded.size() - marker.size() + replacement.size() >
                kMaximumTemplateBytes) {
                return fail("prompt-template.expansion: result exceeds 1 MiB");
            }
            expanded.replace(position, marker.size(), replacement);
            position += replacement.size();
        }
    }
    return expanded;
}

std::vector<std::string> PromptTemplateRegistry::names() const {
    std::vector<std::string> values;
    values.reserve(assets_.size());
    for (const auto& item : assets_) {
        values.push_back(item.first);
    }
    return values;
}

AgentCompletionResult
AgentCompletionResult::success(std::vector<AgentCompletionCandidate> values) {
    AgentCompletionResult result;
    result.candidates = std::move(values);
    return result;
}

AgentCompletionResult AgentCompletionResult::failure(std::string detail) {
    AgentCompletionResult result;
    result.ok = false;
    result.error = std::move(detail);
    return result;
}

bool AgentCompletionRegistry::add(Registration registration,
                                  std::string* error) {
    const auto fail = [error](std::string detail) {
        if (error != nullptr) {
            *error = std::move(detail);
        }
        return false;
    };
    if (!valid_name(registration.name)) {
        return fail("agent-completion.name: expected a stable name");
    }
    if (registration.provider_id.empty() ||
        registration.provider_id.size() > 256) {
        return fail(
            "agent-completion.provider: expected a bounded provider ID");
    }
    if (!registration.adapter) {
        return fail("agent-completion.adapter: callback is required");
    }
    if (adapters_.count(registration.name) != 0) {
        return fail("agent-completion.duplicate: '" + registration.name + "'");
    }
    adapters_.emplace(registration.name, std::move(registration));
    return true;
}

bool AgentCompletionRegistry::remove(std::string_view name) {
    return adapters_.erase(std::string(name)) != 0;
}

const AgentCompletionRegistry::Registration*
AgentCompletionRegistry::lookup(std::string_view name) const {
    const auto found = adapters_.find(name);
    return found == adapters_.end() ? nullptr : &found->second;
}

std::vector<std::string> AgentCompletionRegistry::names() const {
    std::vector<std::string> values;
    values.reserve(adapters_.size());
    for (const auto& item : adapters_) {
        values.push_back(item.first);
    }
    return values;
}

CallbackComposerExternalEditor::CallbackComposerExternalEditor(
    Callback callback)
    : callback_(std::move(callback)) {
    if (!callback_) {
        throw std::invalid_argument(
            "composer external-editor callback is required");
    }
}

std::optional<std::string>
CallbackComposerExternalEditor::edit(std::string_view draft) {
    return callback_(draft);
}

ManagedComposerExternalEditor::ManagedComposerExternalEditor(
    RuntimeSession& session, Callback callback)
    : session_(session), callback_(std::move(callback)) {
    if (!callback_) {
        throw std::invalid_argument(
            "composer external-editor callback is required");
    }
}

std::optional<std::string>
ManagedComposerExternalEditor::edit(std::string_view draft) {
    std::optional<std::string> edited;
    session_.suspend_for([this, draft, &edited] { edited = callback_(draft); });
    return edited;
}

WidgetConfig AgentComposer::composer_config(WidgetConfig config) {
    if (config.type_name == "Widget") {
        config.type_name = "AgentComposer";
    }
    if (config.style_role.empty()) {
        config.style_role = "agent-composer";
    }
    config.focusable = true;
    return config;
}

AgentComposerConfig AgentComposer::validate_config(AgentComposerConfig config) {
    if (config.history_capacity == 0 || config.history_capacity > 10000) {
        throw std::invalid_argument(
            "agent composer history capacity must be in [1, 10000]");
    }
    if (config.undo_capacity == 0 || config.undo_capacity > 10000) {
        throw std::invalid_argument(
            "agent composer undo capacity must be in [1, 10000]");
    }
    if (config.undo_bytes == 0 || config.undo_bytes > (64u << 20)) {
        throw std::invalid_argument(
            "agent composer undo bytes must be in [1, 67108864]");
    }
    if (config.max_paste_bytes == 0 ||
        config.max_paste_bytes > kMaximumComposerPasteBytes) {
        throw std::invalid_argument(
            "agent composer paste bound must be positive and below 1 MiB");
    }
    if (config.completion_budget_ms <= 0 ||
        config.completion_budget_ms > 5000) {
        throw std::invalid_argument(
            "agent composer completion budget must be in [1, 5000] ms");
    }
    if (config.completion_candidates == 0 ||
        config.completion_candidates > 1000) {
        throw std::invalid_argument(
            "agent composer completion limit must be in [1, 1000]");
    }
    if (config.submission_timeout_ms <= 0 ||
        config.submission_timeout_ms > 300000) {
        throw std::invalid_argument(
            "agent composer submission timeout must be in [1, 300000] ms");
    }
    if ((!config.completion_adapter.empty() &&
         !valid_name(config.completion_adapter)) ||
        (!config.highlight_transform.empty() &&
         !valid_name(config.highlight_transform))) {
        throw std::invalid_argument(
            "agent composer hook names must be stable names");
    }
    return config;
}

AgentComposer::AgentComposer(WidgetConfig config, AgentComposerConfig composer)
    : TextArea(composer_config(std::move(config))),
      history_capacity_(
          &properties(), "history_capacity",
          bounded_integer(static_cast<std::int64_t>(
                              validate_config(composer).history_capacity),
                          1, 10000, "agent-composer.history_capacity")),
      undo_capacity_(
          &properties(), "undo_capacity",
          bounded_integer(static_cast<std::int64_t>(composer.undo_capacity), 1,
                          10000, "agent-composer.undo_capacity")),
      undo_bytes_(
          &properties(), "undo_bytes",
          bounded_integer(static_cast<std::int64_t>(composer.undo_bytes), 1,
                          64ll << 20, "agent-composer.undo_bytes")),
      max_paste_bytes_(
          &properties(), "max_paste_bytes",
          bounded_integer(static_cast<std::int64_t>(composer.max_paste_bytes),
                          1,
                          static_cast<std::int64_t>(kMaximumComposerPasteBytes),
                          "agent-composer.max_paste_bytes")),
      completion_budget_ms_(
          &properties(), "completion_budget_ms",
          bounded_integer(composer.completion_budget_ms, 1, 5000,
                          "agent-composer.completion_budget_ms")),
      completion_limit_(
          &properties(), "completion_candidates",
          bounded_integer(
              static_cast<std::int64_t>(composer.completion_candidates), 1,
              1000, "agent-composer.completion_candidates")),
      completion_adapter_(
          &properties(), "completion_adapter",
          registered_name(std::move(composer.completion_adapter),
                          "agent-composer.completion_adapter")),
      highlight_transform_(
          &properties(), "highlight_transform",
          registered_name(std::move(composer.highlight_transform),
                          "agent-composer.highlight_transform")),
      persist_history_(&properties(), "persist_history",
                       boolean_property(composer.persist_history)),
      persist_draft_(&properties(), "persist_draft",
                     boolean_property(composer.persist_draft)),
      submission_timeout_ms_(composer.submission_timeout_ms) {
    set_wrap(TextWrap::Word);
    history_capacity_.add_observer(
        [this](std::int64_t, std::int64_t) { trim_history(); });
    undo_capacity_.add_observer(
        [this](std::int64_t, std::int64_t) { trim_undo(); });
    undo_bytes_.add_observer(
        [this](std::int64_t, std::int64_t) { trim_undo(); });
    completion_adapter_.add_observer(
        [this](const std::string&, const std::string&) {
            cancel_completion();
            completion_candidates_.clear();
        });
    highlight_transform_.add_observer(
        [this](const std::string&, const std::string&) {
            apply_highlight_transform();
        });
    declare_persistence_field(PersistenceField{"history",
                                               "array",
                                               nlohmann::json::array(),
                                               Sensitivity::Sensitive,
                                               {}});
    declare_persistence_field(PersistenceField{
        "draft", "string", nullptr, Sensitivity::Sensitive, {}});
}

AgentComposer::~AgentComposer() {
    detach_composer_services();
    composer_alive_.reset();
}

bool AgentComposer::Snapshot::operator==(const Snapshot& other) const {
    return text == other.text && cursor_line == other.cursor_line &&
           cursor_grapheme == other.cursor_grapheme &&
           anchor_line == other.anchor_line &&
           anchor_grapheme == other.anchor_grapheme;
}

AgentComposer::Snapshot AgentComposer::snapshot() const {
    Snapshot value_snapshot;
    value_snapshot.text = value();
    value_snapshot.cursor_line =
        buffer().find_line(cursor().line_id).value_or(0);
    value_snapshot.cursor_grapheme = cursor().grapheme;
    if (has_selection()) {
        const auto selected = selection();
        const TextLocation anchor =
            selected.second == cursor() ? selected.first : selected.second;
        value_snapshot.anchor_line =
            buffer().find_line(anchor.line_id).value_or(0);
        value_snapshot.anchor_grapheme = anchor.grapheme;
    }
    return value_snapshot;
}

void AgentComposer::restore(const Snapshot& selected) {
    suppress_undo_ = true;
    try {
        set_text(selected.text);
        const std::size_t cursor_line =
            std::min(selected.cursor_line, buffer().size() - 1);
        set_cursor(TextLocation{
            buffer().line(cursor_line).id,
            std::min(selected.cursor_grapheme,
                     text::grapheme_count(buffer().plain_line(cursor_line)))});
        if (selected.anchor_line.has_value()) {
            const std::size_t line =
                std::min(*selected.anchor_line, buffer().size() - 1);
            const TextLocation anchor{
                buffer().line(line).id,
                std::min(selected.anchor_grapheme,
                         text::grapheme_count(buffer().plain_line(line)))};
            const TextLocation current = cursor();
            set_cursor(anchor);
            set_cursor(current, true);
        }
    } catch (...) {
        suppress_undo_ = false;
        throw;
    }
    suppress_undo_ = false;
}

void AgentComposer::push_undo(Snapshot selected) {
    if (!undo_.empty() && undo_.back() == selected) {
        return;
    }
    undo_size_bytes_ += selected.bytes();
    undo_.push_back(std::move(selected));
    redo_.clear();
    trim_undo();
}

void AgentComposer::trim_undo() {
    const std::size_t capacity = static_cast<std::size_t>(undo_capacity_.get());
    const std::size_t bytes = static_cast<std::size_t>(undo_bytes_.get());
    while (!undo_.empty() &&
           (undo_.size() > capacity || undo_size_bytes_ > bytes)) {
        undo_size_bytes_ -= undo_.front().bytes();
        undo_.pop_front();
    }
    while (redo_.size() > capacity) {
        redo_.pop_front();
    }
}

bool AgentComposer::undo() {
    if (undo_.empty()) {
        return false;
    }
    redo_.push_back(snapshot());
    Snapshot selected = std::move(undo_.back());
    undo_size_bytes_ -= selected.bytes();
    undo_.pop_back();
    restore(selected);
    reset_history_navigation();
    return true;
}

bool AgentComposer::redo() {
    if (redo_.empty()) {
        return false;
    }
    Snapshot current = snapshot();
    undo_size_bytes_ += current.bytes();
    undo_.push_back(std::move(current));
    Snapshot selected = std::move(redo_.back());
    redo_.pop_back();
    restore(selected);
    trim_undo();
    reset_history_navigation();
    return true;
}

void AgentComposer::trim_history() {
    const std::size_t capacity =
        static_cast<std::size_t>(history_capacity_.get());
    while (history_.size() > capacity) {
        history_.pop_front();
    }
    reset_history_navigation();
}

void AgentComposer::reset_history_navigation() {
    history_index_.reset();
    history_scratch_.clear();
}

bool AgentComposer::recall_history(std::string selected) {
    set_text(selected);
    move_document_edge(true);
    return true;
}

bool AgentComposer::history_previous() {
    if (history_.empty()) {
        return false;
    }
    if (!history_index_.has_value()) {
        history_scratch_ = value();
        history_index_ = history_.size() - 1;
    } else if (*history_index_ > 0) {
        --*history_index_;
    } else {
        return false;
    }
    return recall_history(history_[*history_index_]);
}

bool AgentComposer::history_next() {
    if (!history_index_.has_value()) {
        return false;
    }
    if (*history_index_ + 1 < history_.size()) {
        ++*history_index_;
        return recall_history(history_[*history_index_]);
    }
    const std::string scratch = std::move(history_scratch_);
    history_index_.reset();
    return recall_history(scratch);
}

std::size_t
AgentComposer::import_history(const std::vector<std::string>& entries) {
    std::size_t imported = 0;
    for (const std::string& entry : entries) {
        const auto clean = sanitize_paste(entry, false, entry.size());
        if (!clean.has_value() || clean->empty()) {
            continue;
        }
        history_.push_back(*clean);
        ++imported;
    }
    trim_history();
    return imported;
}

nlohmann::json
AgentComposer::capture_persistence_field(std::string_view key) const {
    if (key == "history") {
        return std::vector<std::string>(history_.begin(), history_.end());
    }
    if (key == "draft") {
        return value().empty() ? nlohmann::json(nullptr)
                               : nlohmann::json(value());
    }
    return TextArea::capture_persistence_field(key);
}

void AgentComposer::restore_persistence_field(std::string_view key,
                                              const nlohmann::json& value) {
    if (key == "history") {
        if (!value.is_array()) {
            throw WidgetError(
                "agent-composer.persistence: history must be an array");
        }
        std::vector<std::string> entries;
        entries.reserve(value.size());
        for (const auto& item : value) {
            if (!item.is_string()) {
                throw WidgetError("agent-composer.persistence: history must "
                                  "contain strings");
            }
            entries.push_back(item.get<std::string>());
        }
        history_.clear();
        import_history(entries);
        return;
    }
    if (key == "draft") {
        if (value.is_null()) {
            set_text("");
            draft_restored_ = false;
            return;
        }
        if (!value.is_string()) {
            throw WidgetError(
                "agent-composer.persistence: draft must be text or null");
        }
        set_text(value.get<std::string>());
        draft_restored_ = true;
        return;
    }
    TextArea::restore_persistence_field(key, value);
}

std::optional<std::string>
AgentComposer::sanitize_paste(std::string_view source, bool transport_truncated,
                              std::size_t source_bytes) {
    const std::size_t effective =
        source_bytes == 0 ? source.size() : source_bytes;
    if (transport_truncated ||
        effective > static_cast<std::size_t>(max_paste_bytes_.get())) {
        ++rejected_pastes_;
        diagnose(composer_error(
            "paste", "payload exceeds the configured composer bound"));
        return std::nullopt;
    }
    text::SanitizeOptions options;
    options.control = text::ControlPolicy::Drop;
    options.preserve_tabs = true;
    std::string clean = text::sanitize(source, options);
    const std::size_t before = codepoint_count(source);
    const std::size_t after = codepoint_count(clean);
    stripped_paste_codepoints_ += before > after ? before - after : 0;
    return clean;
}

void AgentComposer::mark_paste_region(TextLocation begin, bool bracketed,
                                      bool transport_truncated,
                                      std::size_t source_bytes) {
    paste_region_ = ComposerPasteRegion{begin, cursor(), bracketed,
                                        transport_truncated, source_bytes};
    mark_invalidated(InvalidationClass::Paint);
}

bool AgentComposer::paste(std::string source, bool bracketed,
                          bool transport_truncated, std::size_t source_bytes) {
    return paste_text(std::move(source), bracketed, transport_truncated,
                      source_bytes);
}

bool AgentComposer::paste_text(std::string source, bool bracketed,
                               bool transport_truncated,
                               std::size_t source_bytes) {
    const std::size_t effective =
        source_bytes == 0 ? source.size() : source_bytes;
    std::optional<std::string> clean =
        sanitize_paste(source, transport_truncated, effective);
    if (!clean.has_value()) {
        return false;
    }
    const TextLocation begin = has_selection() ? selection().first : cursor();
    if (!insert(std::move(*clean))) {
        return false;
    }
    mark_paste_region(begin, bracketed, transport_truncated, effective);
    return true;
}

void AgentComposer::on_text_will_change() {
    if (!suppress_undo_) {
        pending_snapshot_ = snapshot();
    }
}

void AgentComposer::on_text_did_change() {
    if (!suppress_undo_ && pending_snapshot_.has_value()) {
        push_undo(std::move(*pending_snapshot_));
    }
    pending_snapshot_.reset();
    paste_region_.reset();
    cancel_completion();
    completion_candidates_.clear();
    apply_highlight_transform();
}

void AgentComposer::on_text_change_cancelled() { pending_snapshot_.reset(); }

void AgentComposer::apply_highlight_transform() {
    if (highlight_transform_.get().empty()) {
        return;
    }
    if (tree() == nullptr || tree()->transform_registry() == nullptr) {
        return;
    }
    const data::TransformRegistry& registry = *tree()->transform_registry();
    const auto placement = registry.placement(highlight_transform_.get());
    if (placement == data::TransformPlacement::ManagedWorker) {
        set_highlights({});
        diagnose("agent-composer.highlight: managed-worker transforms cannot "
                 "run on the UI writer");
        return;
    }
    const data::TransformResult transformed = registry.apply(
        highlight_transform_.get(),
        {{"text", value()},
         {"cursor",
          {{"line_id", cursor().line_id}, {"grapheme", cursor().grapheme}}}});
    if (!transformed.ok || !transformed.value.is_array()) {
        set_highlights({});
        diagnose("agent-composer.highlight: " +
                 (transformed.error.empty() ? "expected an array result"
                                            : transformed.error));
        return;
    }
    std::vector<TextHighlightRule> rules;
    const std::size_t limit =
        std::min<std::size_t>(transformed.value.size(), 64);
    rules.reserve(limit);
    for (std::size_t index = 0; index < limit; ++index) {
        const nlohmann::json& item = transformed.value[index];
        if (!item.is_object() || !item.contains("name") ||
            !item.contains("needle") || !item.at("name").is_string() ||
            !item.at("needle").is_string()) {
            set_highlights({});
            diagnose("agent-composer.highlight: malformed rule at index " +
                     std::to_string(index));
            return;
        }
        rules.push_back(TextHighlightRule{item.at("name").get<std::string>(),
                                          item.at("needle").get<std::string>(),
                                          item.value("case_sensitive", true)});
    }
    std::string error;
    if (!set_highlights(std::move(rules), &error)) {
        set_highlights({});
        diagnose("agent-composer.highlight: " + error);
    }
}

bool AgentComposer::request_completion() {
    cancel_completion();
    completion_candidates_.clear();
    if (completion_adapter_.get().empty() || completions_ == nullptr ||
        scheduler_ == nullptr || tree() == nullptr) {
        diagnose("agent-composer.complete: registered adapter and scheduler "
                 "are required");
        return false;
    }
    const AgentCompletionRegistry::Registration* registration =
        completions_->lookup(completion_adapter_.get());
    if (registration == nullptr) {
        diagnose("agent-composer.complete: unknown registered adapter '" +
                 completion_adapter_.get() + "'");
        return false;
    }
    const AgentCompletionRegistry::Adapter adapter = registration->adapter;
    const std::uint64_t request_id = ++next_completion_id_;
    pending_completion_id_ = request_id;
    const std::int64_t budget = completion_budget_ms_.get();
    std::weak_ptr<int> guard = composer_alive_;
    completion_timer_ = scheduler_->call_later(
        budget,
        [this, guard, request_id] {
            if (!guard.expired() && pending_completion_id_ == request_id) {
                if (completion_cancel_) {
                    try {
                        completion_cancel_();
                    } catch (const std::exception& error) {
                        diagnose(
                            "agent-composer.complete: cancellation failed: " +
                            std::string(error.what()));
                    }
                    completion_cancel_ = {};
                }
                finish_completion(request_id, AgentCompletionResult::failure(
                                                  "request timed out"));
            }
        },
        widget_scope());
    Queue* queue = &tree()->queue();
    const std::string coalesce_key =
        "agent-composer-completion:" + std::string(id());
    AgentCompletionRequest request{
        request_id, value(), cursor(), budget,
        static_cast<std::size_t>(completion_limit_.get())};
    try {
        completion_cancel_ =
            adapter(request, [this, guard, queue, request_id,
                              coalesce_key](AgentCompletionResult result) {
                if (guard.expired()) {
                    return;
                }
                Message message;
                message.lane = Lane::Provider;
                message.coalesce_key = coalesce_key;
                message.replace_on_coalesce = true;
                message.fn = [this, guard, request_id,
                              result = std::move(result)]() mutable {
                    if (!guard.expired()) {
                        finish_completion(request_id, std::move(result));
                    }
                };
                if (queue->post(std::move(message)) == PostResult::Rejected) {
                    dropped_completion_results_.fetch_add(
                        1, std::memory_order_relaxed);
                }
            });
    } catch (const std::exception& error) {
        finish_completion(request_id,
                          AgentCompletionResult::failure(error.what()));
        return false;
    }
    return true;
}

void AgentComposer::finish_completion(std::uint64_t request_id,
                                      AgentCompletionResult result) {
    if (pending_completion_id_ != request_id) {
        return;
    }
    if (scheduler_ != nullptr && completion_timer_ != 0) {
        scheduler_->cancel(completion_timer_);
    }
    completion_timer_ = 0;
    pending_completion_id_.reset();
    completion_cancel_ = {};
    if (!result.ok) {
        completion_candidates_.clear();
        diagnose("agent-composer.complete: " +
                 (result.error.empty() ? "adapter failed" : result.error));
        return;
    }
    const std::size_t limit = static_cast<std::size_t>(completion_limit_.get());
    completion_candidates_.clear();
    completion_candidates_.reserve(std::min(limit, result.candidates.size()));
    for (AgentCompletionCandidate& candidate : result.candidates) {
        if (completion_candidates_.size() == limit) {
            break;
        }
        text::SanitizeOptions options;
        options.control = text::ControlPolicy::Drop;
        candidate.insert_text = text::sanitize(candidate.insert_text, options);
        candidate.display = text::sanitize(candidate.display, options);
        candidate.detail = text::sanitize(candidate.detail, options);
        if (candidate.insert_text.empty() ||
            candidate.insert_text.size() > kMaximumCompletionTextBytes ||
            candidate.display.size() > kMaximumCompletionTextBytes ||
            candidate.detail.size() > kMaximumCompletionDetailBytes) {
            continue;
        }
        if (candidate.display.empty()) {
            candidate.display = candidate.insert_text;
        }
        completion_candidates_.push_back(std::move(candidate));
    }
    mark_invalidated(InvalidationClass::Paint);
}

void AgentComposer::cancel_completion() {
    if (!pending_completion_id_.has_value()) {
        return;
    }
    const std::uint64_t request_id = *pending_completion_id_;
    if (scheduler_ != nullptr && completion_timer_ != 0) {
        scheduler_->cancel(completion_timer_);
    }
    completion_timer_ = 0;
    if (completion_cancel_) {
        try {
            completion_cancel_();
        } catch (const std::exception& error) {
            diagnose("agent-composer.complete: cancellation failed: " +
                     std::string(error.what()));
        }
    }
    completion_cancel_ = {};
    pending_completion_id_.reset();
    (void)request_id;
}

bool AgentComposer::apply_completion(std::size_t index) {
    if (index >= completion_candidates_.size()) {
        return false;
    }
    const std::string selected = completion_candidates_[index].insert_text;
    completion_candidates_.clear();
    return insert(selected);
}

bool AgentComposer::expand_template(std::string_view name,
                                    const nlohmann::json& parameters) {
    if (templates_ == nullptr) {
        diagnose("agent-composer.template: template registry is unavailable");
        return false;
    }
    std::string error;
    std::optional<std::string> expanded =
        templates_->expand(name, parameters, &error);
    if (!expanded.has_value()) {
        diagnose("agent-composer.template: " + error);
        return false;
    }
    return insert(std::move(*expanded));
}

bool AgentComposer::open_external_editor() {
    if (editor_ == nullptr) {
        diagnose("agent-composer.external_editor: managed editor service is "
                 "unavailable");
        return false;
    }
    std::optional<std::string> edited;
    try {
        edited = editor_->edit(value());
    } catch (const std::exception& error) {
        diagnose("agent-composer.external_editor: " +
                 std::string(error.what()));
        return false;
    }
    if (!edited.has_value()) {
        return false;
    }
    const auto clean = sanitize_paste(*edited, false, edited->size());
    if (!clean.has_value()) {
        return false;
    }
    const TextLocation begin{buffer().line(0).id, 0};
    set_text(*clean);
    move_document_edge(true);
    mark_paste_region(begin, false, false, edited->size());
    return true;
}

bool AgentComposer::submit() {
    if (submission_pending_ || value().empty()) {
        return false;
    }
    const std::string draft = value();
    reset_history_navigation();
    const SubmissionHandler submission_handler = submission_handler_;
    if (!submission_handler) {
        history_.push_back(draft);
        trim_history();
        emit_event("text.submitted", {{"value", draft}});
        set_text("");
        return true;
    }
    if (scheduler_ == nullptr || tree() == nullptr) {
        diagnose("agent-composer.submit: scheduler is required for async "
                 "submission");
        return false;
    }
    const std::uint64_t request_id = ++next_submission_id_;
    pending_submission_id_ = request_id;
    submission_pending_ = true;
    pending_submission_draft_ = draft;
    std::weak_ptr<int> guard = composer_alive_;
    Queue* queue = &tree()->queue();
    const std::string coalesce_key =
        "agent-composer-submission:" + std::string(id());
    const auto submitting_thread = std::this_thread::get_id();
    auto inline_result =
        std::make_shared<std::optional<std::pair<bool, std::string>>>();
    submission_timer_ = scheduler_->call_later(
        submission_timeout_ms_,
        [this, guard, request_id] {
            if (guard.expired() || !submission_pending_ ||
                pending_submission_id_ != request_id) {
                return;
            }
            submission_timeouts_.fetch_add(1, std::memory_order_relaxed);
            if (submission_cancel_) {
                try {
                    submission_cancel_();
                } catch (const std::exception& error) {
                    diagnose("agent-composer.submit: cancellation failed: " +
                             std::string(error.what()));
                }
                submission_cancel_ = {};
            }
            finish_submission(request_id, false, "submission timed out");
        },
        widget_scope());
    try {
        submission_cancel_ = submission_handler(
            draft, [this, guard, queue, request_id,
                    coalesce_key, submitting_thread,
                    inline_slot = std::weak_ptr{inline_result}](bool ok,
                                                               std::string error) {
                if (guard.expired() || queue == nullptr) {
                    return;
                }
                // Settle an inline reply after the handler returns, before another keystroke.
                if (std::this_thread::get_id() == submitting_thread) {
                    if (auto result = inline_slot.lock()) {
                        result->emplace(ok, std::move(error));
                        return;
                    }
                }
                Message message;
                message.lane = Lane::Provider;
                message.coalesce_key = coalesce_key;
                message.replace_on_coalesce = true;
                message.fn = [this, guard, request_id, ok,
                              error = std::move(error)]() mutable {
                    if (!guard.expired()) {
                        finish_submission(request_id, ok, std::move(error));
                    }
                };
                if (queue->post(std::move(message)) == PostResult::Rejected) {
                    dropped_submission_results_.fetch_add(
                        1, std::memory_order_relaxed);
                }
            });
    } catch (const std::exception& error) {
        finish_submission(request_id, false, error.what());
        return false;
    }
    auto result = std::move(*inline_result);
    inline_result.reset();
    if (result) {
        finish_submission(request_id, result->first, std::move(result->second));
    }
    return true;
}

void AgentComposer::finish_submission(std::uint64_t request_id, bool ok,
                                      std::string error) {
    if (!submission_pending_ || pending_submission_id_ != request_id) {
        return;
    }
    if (scheduler_ != nullptr && submission_timer_ != 0) {
        scheduler_->cancel(submission_timer_);
    }
    submission_timer_ = 0;
    submission_pending_ = false;
    pending_submission_id_ = 0;
    submission_cancel_ = {};
    if (!ok) {
        pending_submission_draft_.clear();
        diagnose("agent-composer.submit: " +
                 (error.empty() ? "submission failed" : error));
        return;
    }
    const std::string draft = std::move(pending_submission_draft_);
    history_.push_back(draft);
    trim_history();
    emit_event("text.submitted", {{"value", draft}});
    if (value() == draft) {
        set_text("");
    }
}

void AgentComposer::cancel_submission() {
    if (!submission_pending_) {
        return;
    }
    const std::uint64_t request_id = pending_submission_id_;
    if (scheduler_ != nullptr && submission_timer_ != 0) {
        scheduler_->cancel(submission_timer_);
    }
    submission_timer_ = 0;
    if (submission_cancel_) {
        try {
            submission_cancel_();
        } catch (const std::exception& error) {
            diagnose("agent-composer.submit: cancellation failed: " +
                     std::string(error.what()));
        }
    }
    submission_cancel_ = {};
    submission_pending_ = false;
    pending_submission_id_ = 0;
    pending_submission_draft_.clear();
    (void)request_id;
}

bool AgentComposer::cancel_or_clear() {
    if (submission_pending_) {
        cancel_submission();
        return true;
    }
    if (value().empty()) {
        return false;
    }
    set_text("");
    return true;
}

bool AgentComposer::default_key(events::EventContext& context) {
    const events::Node* current = context.current();
    const auto* constant = dynamic_cast<const AgentComposer*>(current);
    if (constant == nullptr) {
        return false;
    }
    AgentComposer* selected = const_cast<AgentComposer*>(constant);
    const std::string key = context.event().payload.value("key", "");
    if (key == "Enter") {
        context.dispatch_command("composer.submit");
    } else if (key == "Ctrl+J") {
        context.dispatch_command("text.insert", {{"text", "\n"}});
    } else if (key == "Alt+Up") {
        context.dispatch_command("composer.history.previous");
    } else if (key == "Alt+Down") {
        context.dispatch_command("composer.history.next");
    } else if (key == "Ctrl+Z") {
        context.dispatch_command("composer.undo");
    } else if (key == "Ctrl+Shift+Z") {
        context.dispatch_command("composer.redo");
    } else if (key == "Ctrl+Space") {
        context.dispatch_command("composer.complete");
    } else if (key == "Esc") {
        context.dispatch_command("composer.cancel");
    } else if (key == "Left" || key == "Shift+Left") {
        context.dispatch_command(
            "text.move_cursor",
            {{"delta", -1}, {"extend", key == "Shift+Left"}});
    } else if (key == "Right" || key == "Shift+Right") {
        context.dispatch_command(
            "text.move_cursor",
            {{"delta", 1}, {"extend", key == "Shift+Right"}});
    } else if (key == "Up" || key == "Shift+Up") {
        context.dispatch_command(
            "text.move_line", {{"delta", -1}, {"extend", key == "Shift+Up"}});
    } else if (key == "Down" || key == "Shift+Down") {
        context.dispatch_command(
            "text.move_line", {{"delta", 1}, {"extend", key == "Shift+Down"}});
    } else if (key == "Backspace" || key == "Delete") {
        context.dispatch_command(
            "text.delete",
            {{"direction", key == "Delete" ? "forward" : "backward"}});
    } else if (key == "Ctrl+A") {
        context.dispatch_command("text.select", {{"mode", "all"}});
    } else if (key == "Ctrl+C" && selected->has_selection()) {
        context.dispatch_command("text.copy");
        selected->clear_selection();
    } else if (key == "Ctrl+X") {
        context.dispatch_command("text.cut");
    } else if (key == "Ctrl+V") {
        context.dispatch_command("text.paste");
    } else if (key == "Home" || key == "End" || key == "Shift+Home" ||
               key == "Shift+End") {
        const bool end = key.find("End") != std::string::npos;
        context.dispatch_command("text.move_boundary",
                                 {{"scope", "line"},
                                  {"edge", end ? "end" : "start"},
                                  {"extend", key.rfind("Shift+", 0) == 0}});
    } else if (key == "Ctrl+Home" || key == "Ctrl+End" ||
               key == "Ctrl+Shift+Home" || key == "Ctrl+Shift+End") {
        const bool end = key.find("End") != std::string::npos;
        context.dispatch_command(
            "text.move_boundary",
            {{"scope", "document"},
             {"edge", end ? "end" : "start"},
             {"extend", key.find("Shift") != std::string::npos}});
    } else {
        return false;
    }
    return true;
}

void AgentComposer::register_composer_commands() {
    if (composer_commands_ == nullptr) {
        return;
    }
    const auto ensure = [this](std::string id, std::string title,
                               std::vector<commands::ArgField> schema = {}) {
        if (!composer_commands_->is_registered(id)) {
            composer_commands_->register_command(
                std::move(id), std::move(title), std::move(schema));
        }
    };
    ensure("composer.submit", "Submit prompt");
    ensure("composer.cancel", "Cancel submission or clear draft");
    ensure("composer.history.previous", "Recall previous prompt");
    ensure("composer.history.next", "Recall next prompt");
    ensure("composer.undo", "Undo composer edit");
    ensure("composer.redo", "Redo composer edit");
    ensure("composer.complete", "Request prompt completion");
    ensure("composer.completion.apply", "Apply completion candidate",
           {{"index", commands::ArgKind::Integer, true}});
    ensure("composer.template.expand", "Expand prompt template",
           {{"name", commands::ArgKind::String, true},
            {"parameters", commands::ArgKind::Object, false, true}});
    ensure("composer.external_editor", "Edit prompt externally");

    std::weak_ptr<int> guard = composer_alive_;
    const auto add = [this,
                      guard](std::string id, commands::CommandHandler handler,
                             commands::EnabledPredicate enabled = nullptr) {
        commands::EnabledPredicate checked;
        if (enabled) {
            checked = [guard, enabled = std::move(enabled)](
                          const commands::CommandContext& context) {
                return !guard.expired() && enabled(context);
            };
        }
        composer_command_handlers_.push_back(composer_commands_->add_handler(
            std::move(id), commands::HandlerTier::WidgetLocal,
            std::string(this->id()), std::move(checked),
            [guard, handler = std::move(handler)](
                const commands::CommandContext& context) {
                return guard.expired() ? commands::CommandResult::failed(
                                             "agent composer was destroyed")
                                       : handler(context);
            }));
    };
    const auto result = [](bool ok, std::string error) {
        return ok ? commands::CommandResult::completed()
                  : commands::CommandResult::failed(std::move(error));
    };
    add(
        "composer.submit",
        [this, result](const commands::CommandContext&) {
            return result(submit(), composer_error(
                                        "submit", "draft is empty or pending"));
        },
        [this](const commands::CommandContext&) {
            return !submission_pending_ && !value().empty();
        });
    add("composer.cancel", [this, result](const commands::CommandContext&) {
        return result(cancel_or_clear(),
                      composer_error("cancel", "nothing to cancel or clear"));
    });
    add("composer.history.previous",
        [this, result](const commands::CommandContext&) {
            return result(history_previous(),
                          composer_error("history", "no previous entry"));
        });
    add("composer.history.next",
        [this, result](const commands::CommandContext&) {
            return result(history_next(),
                          composer_error("history", "no next entry"));
        });
    add("composer.undo", [this, result](const commands::CommandContext&) {
        return result(undo(), composer_error("undo", "undo stack is empty"));
    });
    add("composer.redo", [this, result](const commands::CommandContext&) {
        return result(redo(), composer_error("redo", "redo stack is empty"));
    });
    add("composer.complete", [this, result](const commands::CommandContext&) {
        return result(request_completion(),
                      composer_error("complete", "request was not started"));
    });
    add("composer.completion.apply",
        [this, result](const commands::CommandContext& context) {
            const std::int64_t index =
                context.args.value<std::int64_t>("index", -1);
            return result(index >= 0 &&
                              apply_completion(static_cast<std::size_t>(index)),
                          composer_error("completion", "unknown candidate"));
        });
    add("composer.template.expand",
        [this, result](const commands::CommandContext& context) {
            return result(
                expand_template(
                    context.args.value("name", ""),
                    context.args.value("parameters", nlohmann::json::object())),
                composer_error("template", "expansion failed"));
        });
    add(
        "composer.external_editor",
        [this, result](const commands::CommandContext&) {
            return result(
                open_external_editor(),
                composer_error("external_editor", "edit was not applied"));
        },
        [this](const commands::CommandContext&) { return editor_ != nullptr; });
}

void AgentComposer::on_mount() {
    TextArea::on_mount();
    if (tree() == nullptr) {
        return;
    }
    composer_commands_ = tree()->command_registry();
    completions_ = tree()->agent_completion_registry();
    templates_ = tree()->prompt_template_registry();
    editor_ = tree()->composer_external_editor();
    scheduler_ = tree()->scheduler();
    register_composer_commands();
    if (tree()->router() != nullptr) {
        tree()->router()->set_default_key_handler("AgentComposer", default_key);
    }
    apply_highlight_transform();
}

void AgentComposer::on_unmount() {
    detach_composer_services();
    TextArea::on_unmount();
}

void AgentComposer::detach_composer_services() {
    cancel_completion();
    cancel_submission();
    if (composer_commands_ != nullptr) {
        for (std::uint64_t handler : composer_command_handlers_) {
            composer_commands_->remove_handler(handler);
        }
    }
    composer_command_handlers_.clear();
    composer_commands_ = nullptr;
    completions_ = nullptr;
    templates_ = nullptr;
    editor_ = nullptr;
    scheduler_ = nullptr;
}

bool AgentComposer::extra_marked_location(std::uint64_t line_id,
                                          std::size_t grapheme) const {
    if (!paste_region_.has_value()) {
        return false;
    }
    const auto begin_line = buffer().find_line(paste_region_->begin.line_id);
    const auto end_line = buffer().find_line(paste_region_->end.line_id);
    const auto current_line = buffer().find_line(line_id);
    if (!begin_line.has_value() || !end_line.has_value() ||
        !current_line.has_value() || *current_line < *begin_line ||
        *current_line > *end_line) {
        return false;
    }
    const std::size_t begin =
        *current_line == *begin_line ? paste_region_->begin.grapheme : 0;
    const std::size_t end =
        *current_line == *end_line
            ? paste_region_->end.grapheme
            : text::grapheme_count(buffer().plain_line(*current_line));
    return grapheme >= begin && grapheme < end;
}

Style AgentComposer::extra_marked_style() const {
    Style value_style = resolved_part_style("paste-region");
    value_style.attrs = value_style.attrs.with(Attr::Underline);
    return value_style;
}

std::vector<std::string> AgentComposer::style_parts() const {
    std::vector<std::string> parts = TextArea::style_parts();
    parts.push_back("paste-region");
    parts.push_back("completion");
    parts.push_back("restored-draft");
    return parts;
}

void AgentComposer::on_paint(Painter& painter) const {
    TextArea::on_paint(painter);
    if (completion_candidates_.empty() || content_rect().empty()) {
        return;
    }
    const AgentCompletionCandidate& candidate = completion_candidates_.front();
    std::string summary = "\u203a " + candidate.display;
    if (completion_candidates_.size() > 1) {
        summary +=
            "  (+" + std::to_string(completion_candidates_.size() - 1) + ")";
    }
    Style style = resolved_part_style("completion");
    style.attrs = style.attrs.with(Attr::Reverse);
    painter.write_text(
        Point{content_rect().origin.x, content_rect().bottom() - 1}, summary,
        style);
}

nlohmann::json AgentComposer::inspect() const {
    nlohmann::json output = TextArea::inspect();
    nlohmann::json candidates = nlohmann::json::array();
    for (const AgentCompletionCandidate& candidate : completion_candidates_) {
        candidates.push_back(
            {{"display", candidate.display}, {"detail", candidate.detail}});
    }
    output["accessibility"]["description"] =
        submission_pending_ ? "prompt composer; submission pending"
        : completion_candidates_.empty()
            ? "prompt composer"
            : "prompt composer; " +
                  std::to_string(completion_candidates_.size()) +
                  " completion candidates";
    output["agent_composer"] = {
        {"history_capacity", history_capacity_.get()},
        {"history_size", history_.size()},
        {"history_position", history_index_.has_value()
                                 ? nlohmann::json(*history_index_)
                                 : nlohmann::json(nullptr)},
        {"undo_capacity", undo_capacity_.get()},
        {"undo_bytes", undo_bytes_.get()},
        {"undo_depth", undo_.size()},
        {"redo_depth", redo_.size()},
        {"max_paste_bytes", max_paste_bytes_.get()},
        {"rejected_pastes", rejected_pastes_},
        {"stripped_paste_codepoints", stripped_paste_codepoints_},
        {"paste_region",
         paste_region_.has_value()
             ? nlohmann::json{{"begin",
                               {{"line_id", paste_region_->begin.line_id},
                                {"grapheme", paste_region_->begin.grapheme}}},
                              {"end",
                               {{"line_id", paste_region_->end.line_id},
                                {"grapheme", paste_region_->end.grapheme}}},
                              {"bracketed", paste_region_->bracketed},
                              {"source_bytes", paste_region_->source_bytes},
                              {"transport_truncated",
                               paste_region_->transport_truncated}}
             : nlohmann::json(nullptr)},
        {"completion_adapter", completion_adapter_.get()},
        {"completion_budget_ms", completion_budget_ms_.get()},
        {"completion_candidates_limit", completion_limit_.get()},
        {"completion_pending", pending_completion_id_.has_value()},
        {"completion_results", std::move(candidates)},
        {"dropped_completion_results",
         dropped_completion_results_.load(std::memory_order_relaxed)},
        {"highlight_transform", highlight_transform_.get()},
        {"submission_timeout_ms", submission_timeout_ms_},
        {"submission_pending", submission_pending_},
        {"submission_timeouts",
         submission_timeouts_.load(std::memory_order_relaxed)},
        {"dropped_submission_results",
         dropped_submission_results_.load(std::memory_order_relaxed)},
        {"persist_history", persist_history_.get()},
        {"persist_draft", persist_draft_.get()},
        {"draft_restored", draft_restored_},
        {"template_registry", templates_ != nullptr},
        {"external_editor", editor_ != nullptr},
    };
    return output;
}

} // namespace avui::widgets
