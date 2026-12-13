#include <avui/widgets/agent_participants.hpp>

#include <algorithm>
#include <limits>
#include <map>
#include <set>
#include <sstream>
#include <stdexcept>
#include <utility>

#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::widgets {
namespace {

std::string bounded_participant_text(std::string_view value,
                                    std::size_t maximum,
                                    std::string_view name,
                                    bool allow_empty) {
    std::string safe = text::sanitize(value);
    std::replace(safe.begin(), safe.end(), '\n', ' ');
    if ((!allow_empty && safe.empty()) || safe.size() > maximum) {
        throw std::invalid_argument(std::string(name) +
                                    " must be " +
                                    (allow_empty ? "0.." : "1..") +
                                    std::to_string(maximum) + " bytes");
    }
    return safe;
}

bool valid_participant_kind(SpeakerKind kind) noexcept {
    switch (kind) {
    case SpeakerKind::Owner:
    case SpeakerKind::Persona:
    case SpeakerKind::Delegated:
    case SpeakerKind::Tool: return true;
    }
    return false;
}

bool same_entry(const ParticipantEntry& left, const ParticipantEntry& right) {
    return left.speaker_id == right.speaker_id &&
           left.label == right.label && left.kind == right.kind &&
           left.generation == right.generation && left.state == right.state &&
           left.speech_mode == right.speech_mode &&
           left.authority_label == right.authority_label &&
           left.memory_scope_label == right.memory_scope_label &&
           left.engine == right.engine &&
           left.model_route == right.model_route &&
           left.budget_note == right.budget_note &&
           left.context_note == right.context_note;
}

std::string state_display(std::string_view state) {
    const std::optional<AgentTaskState> parsed =
        agent_task_state_from_string(state);
    if (!parsed.has_value()) {
        return std::string(state);
    }
    std::ostringstream out;
    out << agent_task_state_marker(*parsed) << ' ' << state;
    return out.str();
}

// Duplicate labels gain a retrofitted short-id suffix (AVUI-AGT-026 marker
// parity with the transcript's speaker rendering).
std::string display_label(const ParticipantEntry& entry,
                           const std::map<std::string, std::size_t>& counts) {
    const auto found = counts.find(entry.label);
    if (found == counts.end() || found->second < 2) {
        return entry.label;
    }
    const std::size_t suffix_bytes =
        entry.speaker_id.size() < 4 ? entry.speaker_id.size() : 4;
    return entry.label + "#" +
           entry.speaker_id.substr(entry.speaker_id.size() - suffix_bytes);
}

std::string roster_line(const ParticipantEntry& entry,
                       const std::map<std::string, std::size_t>& counts) {
    std::ostringstream out;
    out << speaker_kind_marker(entry.kind) << ' '
        << display_label(entry, counts) << " \xC2\xB7 "
        << state_display(entry.state);
    return out.str();
}

WidgetConfig roster_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    config.type_name = "ListView";
    config.style_role = "agent-participants-roster";
    config.focusable = false;
    return config;
}

WidgetConfig detail_config(std::string id) {
    WidgetConfig config;
    config.id = std::move(id);
    config.type_name = "TextView";
    config.style_role = "agent-participants-detail";
    config.focusable = false;
    return config;
}

} // namespace

ParticipantDirectory::ParticipantDirectory(std::size_t capacity)
    : capacity_(capacity) {
    if (capacity_ < 1 || capacity_ > kMaxParticipantCapacity) {
        throw std::invalid_argument(
            "participant directory capacity must be in [1, " +
            std::to_string(kMaxParticipantCapacity) + "]");
    }
}

const ParticipantEntry* ParticipantDirectory::entry(
    std::string_view speaker_id) const noexcept {
    const auto found = index_.find(speaker_id);
    if (found == index_.end()) {
        return nullptr;
    }
    return &entries_[found->second];
}

std::optional<std::uint64_t> ParticipantDirectory::generation_of(
    std::string_view speaker_id) const noexcept {
    const ParticipantEntry* found = entry(speaker_id);
    if (found == nullptr) {
        return std::nullopt;
    }
    return found->generation;
}

ParticipantEntry ParticipantDirectory::sanitize_copy(
    const ParticipantEntry& entry) const {
    if (!valid_participant_kind(entry.kind)) {
        throw std::invalid_argument("participant kind must be SpeakerKind");
    }
    ParticipantEntry safe;
    safe.kind = entry.kind;
    safe.generation = entry.generation;
    safe.speaker_id = bounded_participant_text(
        entry.speaker_id, kMaxSpeakerIdBytes, "speaker_id", false);
    safe.label = bounded_participant_text(entry.label,
                                        kMaxParticipantLabelBytes, "label",
                                        false);
    safe.state = bounded_participant_text(entry.state,
                                         kMaxParticipantFieldBytes, "state",
                                         false);
    safe.speech_mode = bounded_participant_text(
        entry.speech_mode, kMaxParticipantFieldBytes, "speech_mode", false);
    safe.authority_label = bounded_participant_text(
        entry.authority_label, kMaxParticipantFieldBytes, "authority_label",
        false);
    safe.memory_scope_label = bounded_participant_text(
        entry.memory_scope_label, kMaxParticipantFieldBytes,
        "memory_scope_label", false);
    safe.engine = bounded_participant_text(entry.engine,
                                          kMaxParticipantFieldBytes, "engine",
                                          true);
    safe.model_route = bounded_participant_text(
        entry.model_route, kMaxParticipantFieldBytes, "model_route", true);
    safe.budget_note = bounded_participant_text(
        entry.budget_note, kMaxParticipantFieldBytes, "budget_note", true);
    safe.context_note = bounded_participant_text(
        entry.context_note, kMaxParticipantContextNoteBytes, "context_note",
        true);
    return safe;
}

bool ParticipantDirectory::apply_snapshot(
    std::vector<ParticipantEntry> new_entries,
    std::optional<std::string> cursor) {
    std::vector<ParticipantEntry> owned;
    owned.reserve(new_entries.size());
    for (const ParticipantEntry& item : new_entries) {
        owned.push_back(sanitize_copy(item));
    }

    std::vector<ParticipantEntry> staged = entries_;
    std::map<std::string, std::size_t, std::less<>> staged_index = index_;
    const auto reindex = [&staged, &staged_index]() {
        staged_index.clear();
        for (std::size_t offset = 0; offset < staged.size(); ++offset) {
            staged_index.emplace(staged[offset].speaker_id, offset);
        }
    };

    bool mutated = false;
    for (const ParticipantEntry& item : owned) {
        const auto found = staged_index.find(item.speaker_id);
        if (found == staged_index.end()) {
            staged_index.emplace(item.speaker_id, staged.size());
            staged.push_back(item);
            mutated = true;
        } else if (!same_entry(staged[found->second], item)) {
            staged[found->second] = item;
            mutated = true;
        }
    }

    // Ids absent from the snapshot are removed; they are not drops.
    std::set<std::string, std::less<>> present;
    for (const ParticipantEntry& item : owned) {
        present.insert(item.speaker_id);
    }
    std::vector<ParticipantEntry> retained;
    retained.reserve(staged.size());
    for (const ParticipantEntry& item : staged) {
        if (present.count(item.speaker_id) != 0) {
            retained.push_back(item);
        }
    }
    if (retained.size() != staged.size()) {
        staged = std::move(retained);
        reindex();
        mutated = true;
    }

    // Overflow evicts drop-oldest and is counted, saturating at the counter
    // bound.
    std::size_t dropped = 0;
    while (staged.size() > capacity_) {
        staged.erase(staged.begin());
        ++dropped;
    }
    if (dropped != 0) {
        reindex();
        mutated = true;
    }

    std::optional<std::string> clamped;
    if (cursor.has_value() && staged_index.count(*cursor) != 0) {
        clamped = cursor;
    }
    if (clamped != cursor_) {
        mutated = true;
    }
    if (!mutated) {
        return false;
    }

    // The revision guard runs before any state is committed, so a rejected
    // snapshot leaves the directory untouched.
    if (revision_ == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error("participant directory revision exhausted");
    }
    entries_ = std::move(staged);
    index_ = std::move(staged_index);
    if (dropped != 0) {
        if (dropped_entries_ >
            std::numeric_limits<std::uint64_t>::max() - dropped) {
            dropped_entries_ = std::numeric_limits<std::uint64_t>::max();
        } else {
            dropped_entries_ += dropped;
        }
    }
    cursor_ = clamped;
    changed();
    return true;
}

void ParticipantDirectory::changed() {
    ++revision_;
    const auto snapshot = observers_;
    for (const auto& [id, observer] : snapshot) {
        (void)id;
        observer();
    }
}

std::uint64_t ParticipantDirectory::add_observer(Observer observer) {
    if (!observer) {
        throw std::invalid_argument(
            "participant directory observer must be callable");
    }
    if (observers_.size() >= kMaxParticipantObservers) {
        throw std::overflow_error(
            "participant directory observer capacity exhausted");
    }
    if (next_observer_id_ == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error(
            "participant directory observer ID exhausted");
    }
    const std::uint64_t id = next_observer_id_++;
    observers_.emplace_back(id, std::move(observer));
    return id;
}

bool ParticipantDirectory::remove_observer(std::uint64_t id) {
    const auto found = std::find_if(observers_.begin(), observers_.end(),
                                    [id](const auto& item) {
                                        return item.first == id;
                                    });
    if (found == observers_.end()) {
        return false;
    }
    observers_.erase(found);
    return true;
}

nlohmann::json ParticipantDirectory::inspect() const {
    nlohmann::json participants = nlohmann::json::array();
    for (const ParticipantEntry& item : entries_) {
        nlohmann::json record = nlohmann::json::object();
        record["speaker_id"] = item.speaker_id;
        record["label"] = item.label;
        record["kind"] = to_string(item.kind);
        record["generation"] = item.generation;
        record["state"] = item.state;
        record["speech_mode"] = item.speech_mode;
        record["authority_label"] = item.authority_label;
        record["memory_scope_label"] = item.memory_scope_label;
        record["engine"] = item.engine;
        record["model_route"] = item.model_route;
        record["budget_note"] = item.budget_note;
        record["context_note"] = item.context_note;
        participants.push_back(std::move(record));
    }
    nlohmann::json out = nlohmann::json::object();
    out["participant_count"] = entries_.size();
    out["capacity"] = capacity_;
    out["cursor"] =
        cursor_.has_value() ? nlohmann::json(*cursor_) : nlohmann::json();
    out["dropped_entries"] = dropped_entries_;
    out["revision"] = revision_;
    out["observer_count"] = observers_.size();
    out["participants"] = std::move(participants);
    out["bounds"] = {
        {"max_capacity", kMaxParticipantCapacity},
        {"max_speaker_id_bytes", kMaxSpeakerIdBytes},
        {"max_label_bytes", kMaxParticipantLabelBytes},
        {"max_field_bytes", kMaxParticipantFieldBytes},
        {"max_context_note_bytes", kMaxParticipantContextNoteBytes},
        {"max_observers", kMaxParticipantObservers},
    };
    return out;
}

WidgetConfig ParticipantPane::participant_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget")
        config.type_name = "ParticipantPane";
    if (config.style_role.empty())
        config.style_role = "agent-participants";
    config.focusable = true;
    return config;
}

ParticipantPane::ParticipantPane(WidgetConfig config)
    : ParticipantPane(std::move(config),
      std::make_shared<ParticipantDirectory>()) {}

ParticipantPane::ParticipantPane(WidgetConfig config,
                                 ParticipantDirectory& directory)
    : ParticipantPane(std::move(config), nullptr, directory) {}

ParticipantPane::ParticipantPane(
    WidgetConfig config, std::shared_ptr<ParticipantDirectory> owned_directory)
    : ParticipantPane(std::move(config), owned_directory, *owned_directory) {}

ParticipantPane::ParticipantPane(
    WidgetConfig config, std::shared_ptr<ParticipantDirectory> owned_directory,
    ParticipantDirectory& directory)
    : DataWidget(participant_config(std::move(config))),
      owned_directory_(std::move(owned_directory)), directory_(directory),
      roster_model_(std::string(id()) + ".roster", "id"),
      detail_buffer_(std::make_shared<TextBuffer>(TextBuffer::Config{
          kParticipantDetailMaxLines, kParticipantDetailMinLineBytes})) {
    auto roster = std::make_unique<ListView>(
        roster_config(std::string(id()) + ".roster"), roster_model_);
    roster_view_ = roster.get();
    add_child(std::move(roster));
    // ListView's own config normalization forces focusability on; the pane
    // owns all keyboard routing, so the roster stays out of focus traversal
    // (the composite's commands fire at the focused pane instead).
    roster_view_->set_focusable(false);
    auto detail = std::make_unique<TextView>(
        detail_config(std::string(id()) + ".detail"), detail_buffer_);
    detail_view_ = detail.get();
    add_child(std::move(detail));
    declare_interaction_dimension("detail", {"inactive", "focused"},
                                  "inactive");
    directory_observer_ = directory_.add_observer([this] { model_changed(); });
    model_changed();
}

ParticipantPane::~ParticipantPane() {
    *alive_ = 1;
    detach_services();
    directory_.remove_observer(directory_observer_);
    // The child panes subscribe to pane members (the roster ListView to
    // roster_model_, the detail TextView to detail_buffer_). Members are
    // destroyed before the base destroys children_, so the panes must go
    // first or their destructors would unsubscribe from freed state (the
    // same MSVC poisoned-heap ordering the graph documents, 2026-09-30).
    destroy_children();
}

const ParticipantEntry* ParticipantPane::selected_entry() const noexcept {
    const auto& key = roster_view_->cursor_key();
    if (key.has_value() && key->is_string()) {
        const ParticipantEntry* selected =
            directory_.entry(key->get<std::string>());
        if (selected != nullptr) {
            return selected;
        }
    }
    const std::optional<std::string>& cursor = directory_.cursor();
    if (cursor.has_value()) {
        return directory_.entry(*cursor);
    }
    return nullptr;
}

std::vector<std::string> ParticipantPane::selected_speaker_ids() const {
    std::vector<std::string> output;
    for (const auto& key : roster_view_->selection().keys()) {
        if (key.is_string() &&
            directory_.entry(key.get<std::string>()) != nullptr) {
            output.push_back(key.get<std::string>());
        }
    }
    return output;
}

void ParticipantPane::reconcile_roster() {
    std::map<std::string, std::size_t> counts;
    for (const ParticipantEntry& item : directory_.entries()) {
        ++counts[item.label];
    }
    for (const ParticipantEntry& item : directory_.entries()) {
        nlohmann::json record = nlohmann::json::object();
        record["id"] = item.speaker_id;
        record["label"] = roster_line(item, counts);
        roster_model_.upsert(record);
    }
    std::set<std::string, std::less<>> retained;
    for (const ParticipantEntry& item : directory_.entries()) {
        retained.insert(item.speaker_id);
    }
    for (const nlohmann::json& key : roster_model_.keys()) {
        if (key.is_string() &&
            retained.count(key.get<std::string>()) == 0) {
            roster_model_.remove(key);
        }
    }
}

void ParticipantPane::model_changed() {
    reconcile_roster();
    if (directory_.size() == 0) {
        set_presentation_state(PresentationState::Empty,
                               PresentationStateMachine::Context{
                                   "No participants"});
    } else if (presentation_state() == PresentationState::Empty) {
        set_presentation_state(PresentationState::Normal);
    }
    rebuild_detail();
    mark_invalidated(InvalidationClass::Paint);
}

void ParticipantPane::rebuild_detail() {
    const ParticipantEntry* selected = selected_entry();
    if (selected == nullptr) {
        detail_view_->set_text("No participant selected");
        return;
    }
    std::map<std::string, std::size_t> counts;
    for (const ParticipantEntry& item : directory_.entries()) {
        ++counts[item.label];
    }
    const std::string display = display_label(*selected, counts);
    std::ostringstream out;
    out << speaker_kind_marker(selected->kind) << ' ' << display << '\n'
        << "Kind: " << to_string(selected->kind) << '\n'
        << "Generation: " << selected->generation << '\n'
        << "State: " << state_display(selected->state) << '\n'
        << "Speech mode: " << selected->speech_mode << '\n'
        << "Authority: " << selected->authority_label << '\n'
        << "Memory scope: " << selected->memory_scope_label << '\n'
        << "Engine: "
        << (selected->engine.empty() ? kUnavailableMarker : selected->engine)
        << '\n'
        << "Model route: "
        << (selected->model_route.empty() ? kUnavailableMarker
                                          : selected->model_route)
        << '\n'
        << "Budget: "
        << (selected->budget_note.empty() ? kUnavailableMarker
                                          : selected->budget_note)
        << '\n'
        << "Context: "
        << (selected->context_note.empty() ? kUnavailableMarker
                                           : selected->context_note);
    detail_view_->set_text(out.str());
}

bool ParticipantPane::focus_detail() {
    rebuild_detail();
    detail_view_->set_focusable(true);
    if (focus_ != nullptr &&
        !focus_->request_focus(*detail_view_, "agent-participants-detail")) {
        detail_view_->set_focusable(false);
        return false;
    }
    detail_focused_ = true;
    set_interaction("detail", "focused");
    return true;
}

bool ParticipantPane::focus_roster() {
    if (focus_ != nullptr &&
        !focus_->request_focus(*this, "agent-participants-return")) {
        return false;
    }
    detail_view_->set_focusable(false);
    detail_focused_ = false;
    set_interaction("detail", "inactive");
    return true;
}

std::vector<std::string> ParticipantPane::style_parts() const {
    return {"roster",
            "detail",
            "speaker-owner",
            "speaker-persona",
            "speaker-delegated",
            "speaker-tool",
            "pending",
            "running",
            "waiting-approval",
            "succeeded",
            "failed",
            "cancelled"};
}

nlohmann::json ParticipantPane::inspect() const {
    nlohmann::json out = DataWidget::inspect();
    out["directory"] = directory_.inspect();
    const ParticipantEntry* selected = selected_entry();
    out["selected_participant"] =
        selected != nullptr ? nlohmann::json(selected->speaker_id)
                             : nlohmann::json(nullptr);
    out["selected_participants"] = selected_speaker_ids();
    out["detail_focused"] = detail_focused_;
    out["accessibility"] = {
        {"role", "list"},
        {"label", "Agent participant roster"},
        {"entry_count", directory_.size()},
        {"selected_count", roster_view_->selection().size()},
        {"detail_role", "document"},
    };
    return out;
}

Size ParticipantPane::on_measure(layout::LayoutContext&, Size available) {
    return available;
}

void ParticipantPane::on_arrange(layout::LayoutContext& context,
                                 Rect content) {
    if (content.size.width >= 60) {
        const std::int32_t detail_width =
            std::max(20, content.size.width / 3);
        const std::int32_t roster_width = content.size.width - detail_width;
        roster_view_->arrange(
            context, Rect{content.origin, Size{roster_width, content.size.height}});
        detail_view_->arrange(
            context,
            Rect{Point{content.origin.x + roster_width, content.origin.y},
                 Size{detail_width, content.size.height}});
    } else {
        const std::int32_t detail_height =
            content.size.height > 3 ? std::max(1, content.size.height / 3) : 0;
        const std::int32_t roster_height = content.size.height - detail_height;
        roster_view_->arrange(
            context, Rect{content.origin, Size{content.size.width, roster_height}});
        detail_view_->arrange(
            context,
            Rect{Point{content.origin.x, content.origin.y + roster_height},
                 Size{content.size.width, detail_height}});
    }
}

void ParticipantPane::paint_children(Painter& painter) const {
    if (presentation_state() == PresentationState::Normal) {
        roster_view_->paint(painter);
        detail_view_->paint(painter);
    }
}

void ParticipantPane::register_commands() {
    if (commands_ == nullptr)
        return;
    const auto ensure = [this](std::string id, std::string title,
                               std::vector<commands::ArgField> schema = {}) {
        if (!commands_->is_registered(id))
            commands_->register_command(std::move(id), std::move(title),
                                        std::move(schema));
    };
    ensure("participant.cursor.move", "Move participant cursor",
           {{"delta", commands::ArgKind::Integer, true}});
    ensure("participant.cursor.page", "Move participant cursor by page",
           {{"pages", commands::ArgKind::Integer, true}});
    ensure("participant.selection.toggle", "Toggle participant selection");
    ensure("participant.selection.clear", "Clear participant selection");
    ensure("participant.detail.open", "Focus participant detail");
    ensure("participant.detail.close",
           "Return focus to participant roster");

    const std::weak_ptr<int> guard = alive_;
    const auto owns = [this](const commands::CommandContext& context) {
        return context.target == this || context.target == roster_view_ ||
               context.target == detail_view_;
    };
    const auto add = [this, guard,
                      owns](std::string id, commands::CommandHandler handler) {
        command_handlers_.push_back(commands_->add_handler(
            std::move(id), commands::HandlerTier::WidgetLocal, "",
            [guard, owns](const commands::CommandContext& context) {
                return !guard.expired() && owns(context);
            },
            [guard, handler = std::move(handler)](
                const commands::CommandContext& context) {
                return guard.expired()
                           ? commands::CommandResult::failed(
                                 "participant pane destroyed")
                           : handler(context);
                }));
    };
    add("participant.cursor.move",
        [this](const commands::CommandContext& context) {
            roster_view_->move_cursor(
                context.args.value<std::int64_t>("delta", 0));
            rebuild_detail();
            return commands::CommandResult::completed();
        });
    add("participant.cursor.page",
        [this](const commands::CommandContext& context) {
            roster_view_->move_cursor_page(
                context.args.value<std::int64_t>("pages", 0));
            rebuild_detail();
            return commands::CommandResult::completed();
        });
    add("participant.selection.toggle", [this](const auto&) {
        roster_view_->toggle_selection();
        return commands::CommandResult::completed(
            {{"selected", selected_speaker_ids()}});
    });
    add("participant.selection.clear", [this](const auto&) {
        roster_view_->clear_selection();
        return commands::CommandResult::completed();
    });
    add("participant.detail.open", [this](const auto&) {
        return focus_detail()
                   ? commands::CommandResult::completed()
                   : commands::CommandResult::failed(
                         "agent-participants: detail focus rejected");
    });
    add("participant.detail.close", [this](const auto&) {
        return focus_roster()
                   ? commands::CommandResult::completed()
                   : commands::CommandResult::failed(
                         "agent-participants: roster focus rejected");
    });
}

void ParticipantPane::register_input_handlers() {
    if (router_ == nullptr)
        return;
    const std::weak_ptr<int> guard = alive_;
    const auto roster_key = [this, guard](events::EventContext& context) {
        if (guard.expired() || detail_focused_ || context.handled())
            return;
        std::string key;
        if (context.event().type == "input.text") {
            // Terminals deliver printable shortcuts as individual graphemes;
            // the roster only claims a literal space.
            if (context.event().payload.value("text", "") != " ")
                return;
            key = "Space";
        } else {
            key = context.event().payload.value("key", "");
        }
        bool handled = true;
        if (key == "Up")
            context.dispatch_command("participant.cursor.move",
                                    {{"delta", -1}});
        else if (key == "Down")
            context.dispatch_command("participant.cursor.move",
                                    {{"delta", 1}});
        else if (key == "PageUp")
            context.dispatch_command("participant.cursor.page",
                                    {{"pages", -1}});
        else if (key == "PageDown")
            context.dispatch_command("participant.cursor.page",
                                    {{"pages", 1}});
        else if (key == "Enter")
            context.dispatch_command("participant.detail.open");
        else if (key == "Space")
            context.dispatch_command("participant.selection.toggle");
        else
            handled = false;
        if (handled)
            context.mark_handled();
    };
    router_handlers_.push_back(
        router_->add_handler(*this, "input.key.pressed", roster_key));
    router_handlers_.push_back(
        router_->add_handler(*this, "input.text", roster_key));
    router_handlers_.push_back(router_->add_handler(
        *detail_view_, "input.key.pressed",
        [guard](events::EventContext& context) {
            if (!guard.expired() &&
                context.event().payload.value("key", "") == "Esc") {
                context.dispatch_command("participant.detail.close");
                context.mark_handled();
            }
        }));
}

void ParticipantPane::on_mount() {
    if (tree() == nullptr)
        return;
    commands_ = tree()->command_registry();
    router_ = tree()->router();
    focus_ = tree()->focus_manager();
    register_commands();
    register_input_handlers();
    rebuild_detail();
}

void ParticipantPane::detach_services() {
    const bool owned_runtime = commands_ != nullptr || router_ != nullptr ||
                              focus_ != nullptr ||
                              !command_handlers_.empty() ||
                              !router_handlers_.empty() ||
                              detail_focused_ || detail_view_->focusable();
    if (commands_ != nullptr) {
        for (const auto id : command_handlers_)
            commands_->remove_handler(id);
    }
    if (router_ != nullptr) {
        for (const auto id : router_handlers_)
            router_->remove_handler(id);
    }
    command_handlers_.clear();
    router_handlers_.clear();
    commands_ = nullptr;
    router_ = nullptr;
    focus_ = nullptr;
    detail_focused_ = false;
    if (owned_runtime) {
        detail_view_->set_focusable(false);
        set_interaction("detail", "inactive");
    }
}

void ParticipantPane::on_unmount() { detach_services(); }

} // namespace avui::widgets
