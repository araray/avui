// Agent participant directory and roster pane (`agent-participants`) —
// AVUI-AGT-026/028. The pane is a read-only composite over a frozen,
// sanitized participant directory: a plain ListView roster plus a bounded
// TextView detail pane. Speaker identity, kind, and routing notes are
// display-only (AVUI-AGT-026 containment): they never reach
// authorization or execution, and the widget owns no host capability seam.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/data/models.hpp>
#include <avui/widgets/agent_graph.hpp>
#include <avui/widgets/agent_transcript.hpp>
#include <avui/widgets/list_view.hpp>
#include <avui/widgets/text_view.hpp>

namespace avui {
namespace events {
class Router;
}
namespace focus {
class FocusManager;
}
namespace widgets {

inline constexpr std::size_t kDefaultParticipantCapacity = 256;
inline constexpr std::size_t kMaxParticipantCapacity = 1024;
inline constexpr std::size_t kMaxSpeakerIdBytes = 256;
inline constexpr std::size_t kMaxParticipantLabelBytes = 128;
inline constexpr std::size_t kMaxParticipantFieldBytes = 64;
inline constexpr std::size_t kMaxParticipantContextNoteBytes = 256;
inline constexpr std::size_t kMaxParticipantObservers = 4096;
inline constexpr std::size_t kParticipantDetailMaxLines = 10'000;
inline constexpr std::size_t kParticipantDetailMinLineBytes = 64;

// Frozen, sanitized, display-only participant record (AVUI-AGT-028). The
// directory sanitizes and bounds copies at snapshot time; nothing here is
// mutable once committed.
struct ParticipantEntry {
    std::string speaker_id;
    std::string label;
    SpeakerKind kind = SpeakerKind::Persona;
    std::uint64_t generation = 0;
    std::string state;
    std::string speech_mode;
    std::string authority_label;
    std::string memory_scope_label;
    std::string engine;
    std::string model_route;
    std::string budget_note;
    std::string context_note;
};

// Insertion-ordered, capacity-bounded participant roster. apply_snapshot is
// full-snapshot reconciliation: absent ids are removed (not counted as
// dropped), overflow evicts drop-oldest, and a cursor pointing at a
// participant absent from the snapshot clamps to none.
class ParticipantDirectory {
  public:
    using Observer = std::function<void()>;

    explicit ParticipantDirectory(
        std::size_t capacity = kDefaultParticipantCapacity);

    std::size_t capacity() const noexcept { return capacity_; }
    const std::vector<ParticipantEntry>& entries() const noexcept {
        return entries_;
    }
    std::size_t size() const noexcept { return entries_.size(); }
    const std::optional<std::string>& cursor() const noexcept {
        return cursor_;
    }
    std::uint64_t dropped_entries() const noexcept { return dropped_entries_; }
    std::uint64_t revision() const noexcept { return revision_; }

    const ParticipantEntry* entry(std::string_view speaker_id) const noexcept;
    std::optional<std::uint64_t>
    generation_of(std::string_view speaker_id) const noexcept;

    // Validates and sanitizes copies first (state untouched on rejection),
    // then commits: order-stable upsert, absent-id removal, drop-oldest
    // overflow, cursor clamp. Returns false when nothing changed.
    bool apply_snapshot(std::vector<ParticipantEntry> entries,
                        std::optional<std::string> cursor);

    std::uint64_t add_observer(Observer observer);
    bool remove_observer(std::uint64_t id);
    nlohmann::json inspect() const;

  private:
    ParticipantEntry sanitize_copy(const ParticipantEntry& entry) const;
    void changed();

    std::size_t capacity_;
    std::vector<ParticipantEntry> entries_;
    std::map<std::string, std::size_t, std::less<>> index_;
    std::optional<std::string> cursor_;
    std::uint64_t dropped_entries_ = 0;
    std::uint64_t revision_ = 0;
    std::uint64_t next_observer_id_ = 1;
    std::vector<std::pair<std::uint64_t, Observer>> observers_;
};

// Composite roster + detail pane (AVUI-AGT-028). The pane owns every
// participant.* command and all keyboard routing; the roster ListView is
// a non-focusable child (its own list.* commands are registered at its
// node and never fire for keyboard events routed at the focused pane).
class ParticipantPane final : public DataWidget {
  public:
    explicit ParticipantPane(WidgetConfig config);
    ParticipantPane(WidgetConfig config, ParticipantDirectory& directory);
    ~ParticipantPane() override;

    ParticipantDirectory& directory() noexcept { return directory_; }
    const ParticipantDirectory& directory() const noexcept {
        return directory_;
    }
    bool owns_directory() const noexcept { return owned_directory_ != nullptr; }
    ListView& roster_view() noexcept { return *roster_view_; }
    const ListView& roster_view() const noexcept { return *roster_view_; }
    TextView& detail_view() noexcept { return *detail_view_; }
    const TextView& detail_view() const noexcept { return *detail_view_; }
    const ParticipantEntry* selected_entry() const noexcept;
    std::vector<std::string> selected_speaker_ids() const;
    bool detail_focused() const noexcept { return detail_focused_; }
    bool focus_detail();
    bool focus_roster();

    std::vector<std::string> style_parts() const override;
    nlohmann::json inspect() const override;
    Size on_measure(layout::LayoutContext& context, Size available) override;
    void on_arrange(layout::LayoutContext& context, Rect content) override;
    void on_mount() override;
    void on_unmount() override;

  protected:
    void paint_content(Painter&) const override {}
    void paint_children(Painter& painter) const override;

  private:
    ParticipantPane(WidgetConfig config,
                     std::shared_ptr<ParticipantDirectory> owned_directory);
    ParticipantPane(WidgetConfig config,
                     std::shared_ptr<ParticipantDirectory> owned_directory,
                     ParticipantDirectory& directory);
    static WidgetConfig participant_config(WidgetConfig config);
    void model_changed();
    void rebuild_detail();
    void reconcile_roster();
    void register_commands();
    void register_input_handlers();
    void detach_services();

    std::shared_ptr<ParticipantDirectory> owned_directory_;
    ParticipantDirectory& directory_;
    data::KeyedListModel roster_model_;
    std::shared_ptr<TextBuffer> detail_buffer_;
    ListView* roster_view_ = nullptr;
    TextView* detail_view_ = nullptr;
    std::uint64_t directory_observer_ = 0;
    bool detail_focused_ = false;
    commands::CommandRegistry* commands_ = nullptr;
    events::Router* router_ = nullptr;
    focus::FocusManager* focus_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::vector<std::uint64_t> router_handlers_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace widgets
} // namespace avui
