// Agent transcript profile widget and bounded block model (AVUI-AGT-001/003
// through AVUI-AGT-005). The widget is a specialization of TextView, so it
// inherits virtualized layout/paint, follow, search, selection, copy, and the
// ordinary bounded Painter path. The model retains blocks by monotonic block
// identity and applies drop-oldest eviction only at block boundaries.
#pragma once

#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/data/streaming.hpp>
#include <avui/widgets/text_view.hpp>

namespace avui::widgets {

inline constexpr std::size_t kDefaultTranscriptBlocks = 10000;
inline constexpr std::size_t kDefaultTranscriptBlockBytes = 256 * 1024;
inline constexpr std::size_t kDefaultTranscriptTotalBytes = 16 * 1024 * 1024;
inline constexpr std::size_t kDefaultTranscriptTotalLines = 100000;

enum class TranscriptRole : std::uint8_t { User, Assistant, System, Tool };
const char* to_string(TranscriptRole role) noexcept;
std::optional<TranscriptRole>
transcript_role_from_string(std::string_view value) noexcept;

enum class TranscriptStatus : std::uint8_t {
    Pending,
    Streaming,
    Complete,
    Failed,
    Cancelled,
    InterruptedGap,
};
const char* to_string(TranscriptStatus status) noexcept;
std::optional<TranscriptStatus>
transcript_status_from_string(std::string_view value) noexcept;

enum class TranscriptTimestampMode : std::uint8_t { Absolute, Relative };
const char* to_string(TranscriptTimestampMode mode) noexcept;
std::optional<TranscriptTimestampMode>
transcript_timestamp_mode_from_string(std::string_view value) noexcept;

enum class SpeakerKind : std::uint8_t { Owner, Persona, Delegated, Tool };
const char* to_string(SpeakerKind kind) noexcept;
std::optional<SpeakerKind>
speaker_kind_from_string(std::string_view value) noexcept;
std::string_view speaker_kind_marker(SpeakerKind kind) noexcept;

// Frozen, sanitized, display-only speaker attribution (AVUI-AGT-026). Kind
// and label never reach authorization; only the rendering path consumes them.
struct TranscriptSpeaker {
    std::string speaker_id;
    std::string label;
    SpeakerKind kind = SpeakerKind::Persona;
    std::optional<std::uint64_t> generation;
};

struct AgentTranscriptConfig {
    std::size_t capacity = kDefaultTranscriptBlocks;
    std::size_t max_block_bytes = kDefaultTranscriptBlockBytes;
    std::size_t max_total_bytes = kDefaultTranscriptTotalBytes;
    std::size_t max_total_lines = kDefaultTranscriptTotalLines;
    bool persist_content = false;
};

struct TranscriptBlock {
    std::uint64_t id = 0;
    TranscriptRole role = TranscriptRole::System;
    std::string content;
    std::int64_t timestamp_ms = 0;
    TranscriptStatus status = TranscriptStatus::Complete;
    bool collapsed = false;
    bool truncated = false;
    std::string tool_name;
    std::string call_id;
    std::string trace_id;
    std::string error_digest;
    std::optional<std::uint64_t> gap_from;
    std::optional<std::uint64_t> gap_to;
    bool content_available = true;
    std::optional<TranscriptSpeaker> speaker;
};

enum class TranscriptChangeKind : std::uint8_t {
    Reset,
    BlockAppended,
    HeaderUpdated,
    BodyUpdated,
    ChunkAppended,
};

struct TranscriptChange {
    TranscriptChangeKind kind = TranscriptChangeKind::Reset;
    std::uint64_t block_id = 0;
    std::string appended_text;
    std::vector<std::uint64_t> evicted_block_ids;
};

class AgentTranscriptModel {
  public:
    using Observer = std::function<void(const TranscriptChange&)>;

    explicit AgentTranscriptModel(AgentTranscriptConfig config = {});

    const AgentTranscriptConfig& config() const noexcept { return config_; }
    const std::deque<TranscriptBlock>& blocks() const noexcept { return blocks_; }
    const TranscriptBlock* block(std::uint64_t id) const noexcept;
    std::size_t size() const noexcept { return blocks_.size(); }
    bool empty() const noexcept { return blocks_.empty(); }
    std::uint64_t revision() const noexcept { return revision_; }
    std::uint64_t dropped_blocks() const noexcept { return dropped_blocks_; }
    std::uint64_t dropped_bytes() const noexcept { return dropped_bytes_; }
    std::uint64_t truncated_blocks() const noexcept {
        return truncated_blocks_;
    }
    std::uint64_t sequence_gaps() const noexcept { return sequence_gaps_; }
    std::uint64_t missing_sequences() const noexcept {
        return missing_sequences_;
    }
    std::size_t retained_bytes() const noexcept { return retained_bytes_; }
    std::size_t retained_lines() const noexcept { return retained_lines_; }

    std::uint64_t append_block(TranscriptRole role, std::string content,
                               std::int64_t timestamp_ms,
                               TranscriptStatus status =
                                   TranscriptStatus::Complete,
                               std::string tool_name = {},
                               std::string call_id = {},
                               std::string error_digest = {},
                               std::string trace_id = {},
                               std::optional<TranscriptSpeaker> speaker =
                                   std::nullopt);
    std::uint64_t append_gap(std::uint64_t from_sequence,
                             std::uint64_t to_sequence,
                             std::int64_t timestamp_ms);
    bool append_chunk(std::uint64_t block_id, std::string_view chunk);
    bool set_status(std::uint64_t block_id, TranscriptStatus status,
                    std::string error_digest = {});
    bool mark_cancelled(std::uint64_t block_id) {
        return set_status(block_id, TranscriptStatus::Cancelled);
    }
    bool set_collapsed(std::uint64_t block_id, bool collapsed);
    bool toggle_collapsed(std::uint64_t block_id);
    void clear();

    std::uint64_t add_observer(Observer observer);
    bool remove_observer(std::uint64_t id);
    nlohmann::json inspect() const;
    nlohmann::json persistence_metadata() const;
    nlohmann::json persistence_content() const;
    void restore_persistence(const nlohmann::json& metadata,
                             const nlohmann::json& content = nullptr);

  private:
    struct BoundedText {
        std::string value;
        bool truncated = false;
    };

    static bool legal_status(TranscriptRole role, TranscriptStatus status);
    static bool legal_transition(TranscriptStatus from,
                                 TranscriptStatus to) noexcept;
    static std::size_t line_count(std::string_view value) noexcept;
    BoundedText bounded_content(std::string_view value) const;
    BoundedText bounded_safe_content(std::string value) const;
    TranscriptBlock* mutable_block(std::uint64_t id) noexcept;
    std::vector<std::uint64_t> enforce_retention();
    void notify(TranscriptChange change);
    void bump_revision();

    AgentTranscriptConfig config_;
    std::deque<TranscriptBlock> blocks_;
    std::size_t retained_bytes_ = 0;
    std::size_t retained_lines_ = 0;
    std::uint64_t next_block_id_ = 1;
    std::uint64_t revision_ = 0;
    std::uint64_t dropped_blocks_ = 0;
    std::uint64_t dropped_bytes_ = 0;
    std::uint64_t truncated_blocks_ = 0;
    std::uint64_t sequence_gaps_ = 0;
    std::uint64_t missing_sequences_ = 0;
    std::uint64_t next_observer_id_ = 1;
    std::vector<std::pair<std::uint64_t, Observer>> observers_;
};

// Profile token adapter. It uses the generic frame-cadence token adapter and
// StreamSequencer, materializes every detected gap as an INTERRUPTED-GAP
// block, and opens a fresh streaming segment after the marker so visible
// ordering remains exact.
class AgentTranscriptStream {
  public:
    AgentTranscriptStream(AgentTranscriptModel& model, TranscriptRole role,
                          std::int64_t timestamp_ms,
                          std::string tool_name = {},
                          std::string call_id = {},
                          std::int64_t frame_ms =
                              data::TokenStreamAdapter::kDefaultFrameMs,
                          data::StreamSequencer::Config sequencer = {},
                          std::string trace_id = {},
                          std::optional<TranscriptSpeaker> speaker =
                              std::nullopt);

    void feed(std::string_view chunk, std::uint64_t sequence,
              std::int64_t now_ms);
    bool flush_due(std::int64_t now_ms);
    void finish(std::int64_t now_ms,
                TranscriptStatus status = TranscriptStatus::Complete,
                std::string error_digest = {});
    void cancel(std::int64_t now_ms);

    std::uint64_t active_block_id() const noexcept { return active_block_id_; }
    std::uint64_t batches() const noexcept { return tokens_.batches(); }
    const data::StreamSequencer& sequencer() const noexcept {
        return sequencer_;
    }
    bool finished() const noexcept { return finished_; }

  private:
    void process(std::vector<nlohmann::json> records, std::int64_t now_ms);
    void drain_batches();
    void split_for_gap(const nlohmann::json& marker, std::int64_t now_ms);

    AgentTranscriptModel& model_;
    TranscriptRole role_;
    std::int64_t timestamp_ms_;
    std::string tool_name_;
    std::string call_id_;
    std::string trace_id_;
    std::optional<TranscriptSpeaker> speaker_;
    data::TokenStreamAdapter tokens_;
    data::StreamSequencer sequencer_;
    std::uint64_t active_block_id_ = 0;
    bool finished_ = false;
};

class AgentTranscript final : public TextView {
  public:
    explicit AgentTranscript(WidgetConfig config,
                             AgentTranscriptConfig model_config = {});
    AgentTranscript(WidgetConfig config, AgentTranscriptModel& model);
    ~AgentTranscript() override;

    AgentTranscriptModel& model() noexcept { return model_; }
    const AgentTranscriptModel& model() const noexcept { return model_; }
    TranscriptTimestampMode timestamp_mode() const noexcept;
    void set_timestamp_mode(TranscriptTimestampMode mode);
    bool persist_content() const noexcept { return persist_content_.get(); }
    void set_persist_content(bool enabled) { persist_content_.set(enabled); }
    nlohmann::json viewport_state() const;
    void restore_viewport_state(const nlohmann::json& state);

    std::vector<std::string> style_parts() const override;
    nlohmann::json inspect() const override;
    void on_mount() override;
    void on_unmount() override;

  private:
    AgentTranscript(WidgetConfig config,
                    std::shared_ptr<AgentTranscriptModel> owned_model);
    AgentTranscript(WidgetConfig config,
                    std::shared_ptr<AgentTranscriptModel> owned_model,
                    AgentTranscriptModel& model);
    static WidgetConfig transcript_config(WidgetConfig config);
    static TextBuffer::Config
    projection_config(const AgentTranscriptConfig& config);
    static std::string render_timestamp(std::int64_t timestamp_ms,
                                        TranscriptTimestampMode mode,
                                        std::int64_t origin_ms);
    std::string render_header(const TranscriptBlock& block) const;
    std::string render_body(const TranscriptBlock& block) const;
    void note_speaker_label(std::uint64_t block_id, const std::string& label);
    void forget_speaker_label(std::uint64_t block_id);
    void rebuild_projection();
    void append_projection(const TranscriptBlock& block);
    void update_header(std::uint64_t block_id);
    void update_body(std::uint64_t block_id);
    void apply_evictions(const std::vector<std::uint64_t>& evicted);
    void note_model_change(const TranscriptChange& change);
    void update_all_headers();
    void register_transcript_commands();
    void detach_transcript_commands();
    void audit_persist_content_enabled();
    nlohmann::json accessibility_block(const TranscriptBlock& block) const;

    std::shared_ptr<AgentTranscriptModel> owned_model_;
    AgentTranscriptModel& model_;
    std::uint64_t model_observer_ = 0;
    std::map<std::uint64_t, std::uint64_t> header_lines_;
    std::map<std::uint64_t, std::string> speaker_labels_;
    std::map<std::string, std::size_t> speaker_label_counts_;
    std::set<std::string> duplicate_speaker_labels_;
    Property<std::string> timestamp_mode_;
    Property<bool> persist_content_;
    bool persist_content_audited_ = false;
    std::uint64_t persist_content_audit_sequence_ = 0;
    commands::CommandRegistry* transcript_commands_ = nullptr;
    std::vector<std::uint64_t> transcript_command_handlers_;
    std::shared_ptr<int> transcript_alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
