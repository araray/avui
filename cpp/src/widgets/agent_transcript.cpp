#include <avui/widgets/agent_transcript.hpp>

#include <algorithm>
#include <ctime>
#include <iomanip>
#include <iterator>
#include <limits>
#include <set>
#include <sstream>
#include <stdexcept>
#include <utility>

#include <avui/control/audit.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaximumTranscriptBlocks = 100000;
constexpr std::size_t kMaximumTranscriptBytes = 256 * 1024 * 1024;
constexpr std::size_t kMaximumTranscriptLines = 1000000;
constexpr std::size_t kMaximumMetadataBytes = 4096;
constexpr std::string_view kTruncatedMarker = " … [block truncated]";

std::string bounded_metadata(std::string_view value, std::size_t maximum,
                             std::string_view name, bool allow_empty = true) {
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

bool valid_speaker_kind(SpeakerKind kind) noexcept {
    switch (kind) {
    case SpeakerKind::Owner:
    case SpeakerKind::Persona:
    case SpeakerKind::Delegated:
    case SpeakerKind::Tool: return true;
    }
    return false;
}

std::string status_label(TranscriptStatus status) {
    return std::string(to_string(status));
}

nlohmann::json speaker_json(const std::optional<TranscriptSpeaker>& speaker) {
    if (!speaker.has_value()) {
        return nullptr;
    }
    return {{"speaker_id", speaker->speaker_id},
            {"label", speaker->label},
            {"kind", to_string(speaker->kind)},
            {"generation", speaker->generation.has_value()
                                ? nlohmann::json(*speaker->generation)
                                : nlohmann::json(nullptr)}};
}

} // namespace

const char* to_string(TranscriptRole role) noexcept {
    switch (role) {
    case TranscriptRole::User: return "user";
    case TranscriptRole::Assistant: return "assistant";
    case TranscriptRole::System: return "system";
    case TranscriptRole::Tool: return "tool";
    }
    return "system";
}

std::optional<TranscriptRole>
transcript_role_from_string(std::string_view value) noexcept {
    if (value == "user") return TranscriptRole::User;
    if (value == "assistant") return TranscriptRole::Assistant;
    if (value == "system") return TranscriptRole::System;
    if (value == "tool") return TranscriptRole::Tool;
    return std::nullopt;
}

const char* to_string(TranscriptStatus status) noexcept {
    switch (status) {
    case TranscriptStatus::Pending: return "PENDING";
    case TranscriptStatus::Streaming: return "STREAMING";
    case TranscriptStatus::Complete: return "COMPLETE";
    case TranscriptStatus::Failed: return "FAILED";
    case TranscriptStatus::Cancelled: return "CANCELLED";
    case TranscriptStatus::InterruptedGap: return "INTERRUPTED-GAP";
    }
    return "FAILED";
}

std::optional<TranscriptStatus>
transcript_status_from_string(std::string_view value) noexcept {
    if (value == "PENDING") return TranscriptStatus::Pending;
    if (value == "STREAMING") return TranscriptStatus::Streaming;
    if (value == "COMPLETE") return TranscriptStatus::Complete;
    if (value == "FAILED") return TranscriptStatus::Failed;
    if (value == "CANCELLED") return TranscriptStatus::Cancelled;
    if (value == "INTERRUPTED-GAP") return TranscriptStatus::InterruptedGap;
    return std::nullopt;
}

const char* to_string(TranscriptTimestampMode mode) noexcept {
    switch (mode) {
    case TranscriptTimestampMode::Absolute: return "absolute";
    case TranscriptTimestampMode::Relative: return "relative";
    }
    return "absolute";
}

std::optional<TranscriptTimestampMode>
transcript_timestamp_mode_from_string(std::string_view value) noexcept {
    if (value == "absolute") return TranscriptTimestampMode::Absolute;
    if (value == "relative") return TranscriptTimestampMode::Relative;
    return std::nullopt;
}

const char* to_string(SpeakerKind kind) noexcept {
    switch (kind) {
    case SpeakerKind::Owner: return "owner";
    case SpeakerKind::Persona: return "persona";
    case SpeakerKind::Delegated: return "delegated";
    case SpeakerKind::Tool: return "tool";
    }
    return "persona";
}

std::optional<SpeakerKind>
speaker_kind_from_string(std::string_view value) noexcept {
    if (value == "owner") return SpeakerKind::Owner;
    if (value == "persona") return SpeakerKind::Persona;
    if (value == "delegated") return SpeakerKind::Delegated;
    if (value == "tool") return SpeakerKind::Tool;
    return std::nullopt;
}

std::string_view speaker_kind_marker(SpeakerKind kind) noexcept {
    switch (kind) {
    case SpeakerKind::Owner: return "[*]";
    case SpeakerKind::Persona: return "[p]";
    case SpeakerKind::Delegated: return "[d]";
    case SpeakerKind::Tool: return "[t]";
    }
    return "[p]";
}

AgentTranscriptModel::AgentTranscriptModel(AgentTranscriptConfig config)
    : config_(config) {
    if (config_.capacity == 0 ||
        config_.capacity > kMaximumTranscriptBlocks) {
        throw std::invalid_argument(
            "agent transcript capacity must be in [1, 100000]");
    }
    if (config_.max_block_bytes < kTruncatedMarker.size() + 1 ||
        config_.max_block_bytes > kMaximumTranscriptBytes) {
        throw std::invalid_argument(
            "agent transcript max_block_bytes is outside its bounded range");
    }
    if (config_.max_total_bytes < config_.max_block_bytes ||
        config_.max_total_bytes > kMaximumTranscriptBytes) {
        throw std::invalid_argument(
            "agent transcript max_total_bytes must contain one block and stay bounded");
    }
    if (config_.max_total_lines == 0 ||
        config_.max_total_lines > kMaximumTranscriptLines) {
        throw std::invalid_argument(
            "agent transcript max_total_lines must be in [1, 1000000]");
    }
}

const TranscriptBlock*
AgentTranscriptModel::block(std::uint64_t id) const noexcept {
    const auto found = std::find_if(
        blocks_.begin(), blocks_.end(),
        [id](const TranscriptBlock& candidate) { return candidate.id == id; });
    return found == blocks_.end() ? nullptr : &*found;
}

TranscriptBlock*
AgentTranscriptModel::mutable_block(std::uint64_t id) noexcept {
    const auto found = std::find_if(
        blocks_.begin(), blocks_.end(),
        [id](const TranscriptBlock& candidate) { return candidate.id == id; });
    return found == blocks_.end() ? nullptr : &*found;
}

bool AgentTranscriptModel::legal_status(TranscriptRole role,
                                        TranscriptStatus status) {
    switch (role) {
    case TranscriptRole::User:
    case TranscriptRole::Assistant:
    case TranscriptRole::System:
    case TranscriptRole::Tool: break;
    default: return false;
    }
    switch (status) {
    case TranscriptStatus::InterruptedGap:
        return role == TranscriptRole::System;
    case TranscriptStatus::Streaming:
        return role == TranscriptRole::Assistant ||
               role == TranscriptRole::Tool;
    case TranscriptStatus::Pending:
    case TranscriptStatus::Complete:
    case TranscriptStatus::Failed:
    case TranscriptStatus::Cancelled: return true;
    default: return false;
    }
}

bool AgentTranscriptModel::legal_transition(TranscriptStatus from,
                                            TranscriptStatus to) noexcept {
    if (from == to) {
        return true;
    }
    switch (from) {
    case TranscriptStatus::Pending:
        return to == TranscriptStatus::Streaming ||
               to == TranscriptStatus::Complete ||
               to == TranscriptStatus::Failed ||
               to == TranscriptStatus::Cancelled;
    case TranscriptStatus::Streaming:
        return to == TranscriptStatus::Complete ||
               to == TranscriptStatus::Failed ||
               to == TranscriptStatus::Cancelled;
    case TranscriptStatus::Complete:
    case TranscriptStatus::Failed:
    case TranscriptStatus::Cancelled:
    case TranscriptStatus::InterruptedGap: return false;
    }
    return false;
}

std::size_t AgentTranscriptModel::line_count(std::string_view value) noexcept {
    return 1 + static_cast<std::size_t>(
                   std::count(value.begin(), value.end(), '\n'));
}

AgentTranscriptModel::BoundedText
AgentTranscriptModel::bounded_content(std::string_view value) const {
    return bounded_safe_content(text::sanitize(value));
}

AgentTranscriptModel::BoundedText
AgentTranscriptModel::bounded_safe_content(std::string safe) const {
    if (safe.size() <= config_.max_block_bytes &&
        line_count(safe) <= config_.max_total_lines) {
        return {std::move(safe), false};
    }

    std::string output;
    output.reserve(std::min(config_.max_block_bytes, safe.size()));
    std::size_t lines = 1;
    const auto clusters = text::grapheme_clusters(safe);
    for (const auto& cluster : clusters) {
        const std::string_view selected =
            std::string_view(safe).substr(cluster.byte_offset,
                                          cluster.byte_length);
        const bool newline = selected == "\n";
        if ((newline && lines >= config_.max_total_lines) ||
            output.size() + selected.size() + kTruncatedMarker.size() >
                config_.max_block_bytes) {
            break;
        }
        output.append(selected);
        if (newline) {
            ++lines;
        }
    }
    output.append(kTruncatedMarker);
    return {std::move(output), true};
}

std::vector<std::uint64_t> AgentTranscriptModel::enforce_retention() {
    std::vector<std::uint64_t> evicted;
    while (blocks_.size() > 1 &&
           (blocks_.size() > config_.capacity ||
            retained_bytes_ > config_.max_total_bytes ||
            retained_lines_ > config_.max_total_lines)) {
        const TranscriptBlock& selected = blocks_.front();
        evicted.push_back(selected.id);
        const std::size_t selected_bytes =
            selected.content_available ? selected.content.size() : 0;
        const std::size_t selected_lines =
            selected.content_available ? line_count(selected.content) : 0;
        retained_bytes_ -= selected_bytes;
        retained_lines_ -= selected_lines;
        ++dropped_blocks_;
        dropped_bytes_ += selected_bytes;
        blocks_.pop_front();
    }
    return evicted;
}

void AgentTranscriptModel::bump_revision() {
    if (revision_ == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error("agent transcript revision exhausted");
    }
    ++revision_;
}

void AgentTranscriptModel::notify(TranscriptChange change) {
    const auto snapshot = observers_;
    for (const auto& [id, observer] : snapshot) {
        (void)id;
        if (observer) {
            observer(change);
        }
    }
}

std::uint64_t AgentTranscriptModel::append_block(
    TranscriptRole role, std::string content, std::int64_t timestamp_ms,
    TranscriptStatus status, std::string tool_name, std::string call_id,
    std::string error_digest, std::string trace_id,
    std::optional<TranscriptSpeaker> speaker) {
    if (timestamp_ms < 0) {
        throw std::invalid_argument(
            "agent transcript timestamp must be non-negative");
    }
    if (!legal_status(role, status)) {
        throw std::invalid_argument(
            "agent transcript role/status combination is invalid");
    }
    if (status == TranscriptStatus::InterruptedGap) {
        throw std::invalid_argument(
            "interrupted-gap blocks must be created by append_gap");
    }
    if (speaker.has_value()) {
        if (!valid_speaker_kind(speaker->kind)) {
            throw std::invalid_argument(
                "transcript speaker kind must be SpeakerKind");
        }
        speaker->speaker_id = bounded_metadata(speaker->speaker_id, 256,
                                               "transcript speaker ID", false);
        speaker->label = bounded_metadata(speaker->label, 128,
                                         "transcript speaker label", false);
    }
    if (role == TranscriptRole::Tool) {
        tool_name = bounded_metadata(tool_name, 256, "tool name", false);
        call_id = bounded_metadata(call_id, 256, "tool call ID", false);
        trace_id =
            bounded_metadata(trace_id, 256, "tool trace ID");
    } else if (!tool_name.empty() || !call_id.empty() || !trace_id.empty()) {
        throw std::invalid_argument(
            "only tool transcript blocks may carry tool metadata");
    }
    error_digest = bounded_metadata(error_digest, kMaximumMetadataBytes,
                                    "transcript error digest");
    if (next_block_id_ == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error("agent transcript block ID space exhausted");
    }
    BoundedText bounded = bounded_content(content);
    const std::uint64_t id = next_block_id_++;
    blocks_.push_back(TranscriptBlock{id,
                                      role,
                                      std::move(bounded.value),
                                      timestamp_ms,
                                      status,
                                      false,
                                      bounded.truncated,
                                      std::move(tool_name),
                                      std::move(call_id),
                                      std::move(trace_id),
                                      std::move(error_digest),
                                      std::nullopt,
                                      std::nullopt,
                                      true,
                                      std::move(speaker)});
    retained_bytes_ += blocks_.back().content.size();
    retained_lines_ += line_count(blocks_.back().content);
    if (blocks_.back().truncated) {
        ++truncated_blocks_;
    }
    std::vector<std::uint64_t> evicted = enforce_retention();
    bump_revision();
    notify(TranscriptChange{TranscriptChangeKind::BlockAppended, id, {},
                            std::move(evicted)});
    return id;
}

std::uint64_t AgentTranscriptModel::append_gap(
    std::uint64_t from_sequence, std::uint64_t to_sequence,
    std::int64_t timestamp_ms) {
    if (timestamp_ms < 0) {
        throw std::invalid_argument(
            "agent transcript timestamp must be non-negative");
    }
    if (to_sequence < from_sequence) {
        throw std::invalid_argument(
            "agent transcript gap range must be ordered");
    }
    if (next_block_id_ == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error("agent transcript block ID space exhausted");
    }
    if (from_sequence == 0 &&
        to_sequence == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error(
            "agent transcript gap size is not representable");
    }
    const std::uint64_t missing = to_sequence - from_sequence + 1;
    if (sequence_gaps_ == std::numeric_limits<std::uint64_t>::max() ||
        missing_sequences_ >
        std::numeric_limits<std::uint64_t>::max() - missing) {
        throw std::overflow_error(
            "agent transcript missing-sequence counter exhausted");
    }
    BoundedText bounded = bounded_content(
        "messages lost here (sequence " + std::to_string(from_sequence) +
            ".." + std::to_string(to_sequence) + ")");
    const std::uint64_t id = next_block_id_++;
    blocks_.push_back(TranscriptBlock{id,
                                      TranscriptRole::System,
                                      std::move(bounded.value),
                                      timestamp_ms,
                                      TranscriptStatus::InterruptedGap,
                                      false,
                                      bounded.truncated,
                                      {},
                                      {},
                                      {},
                                      {},
                                      from_sequence,
                                      to_sequence,
                                      true,
                                      std::nullopt});
    retained_bytes_ += blocks_.back().content.size();
    retained_lines_ += line_count(blocks_.back().content);
    if (blocks_.back().truncated) {
        ++truncated_blocks_;
    }
    ++sequence_gaps_;
    missing_sequences_ += missing;
    std::vector<std::uint64_t> evicted = enforce_retention();
    bump_revision();
    notify(TranscriptChange{TranscriptChangeKind::BlockAppended, id, {},
                            std::move(evicted)});
    return id;
}

bool AgentTranscriptModel::append_chunk(std::uint64_t block_id,
                                        std::string_view chunk) {
    TranscriptBlock* selected = mutable_block(block_id);
    if (selected == nullptr) {
        return false;
    }
    if (selected != &blocks_.back() ||
        selected->status != TranscriptStatus::Streaming ||
        selected->truncated) {
        return false;
    }
    const std::string previous_content = selected->content;
    const std::size_t previous_bytes = selected->content.size();
    const std::size_t previous_lines = line_count(selected->content);
    BoundedText bounded = bounded_safe_content(
        selected->content + text::sanitize(chunk));
    if (bounded.value == selected->content) {
        return false;
    }
    retained_bytes_ -= previous_bytes;
    retained_lines_ -= previous_lines;
    selected->content = std::move(bounded.value);
    if (bounded.truncated && !selected->truncated) {
        selected->truncated = true;
        ++truncated_blocks_;
    }
    retained_bytes_ += selected->content.size();
    retained_lines_ += line_count(selected->content);
    std::vector<std::uint64_t> evicted = enforce_retention();
    std::string appended;
    if (selected->content.size() >= previous_bytes &&
        selected->content.compare(0, previous_bytes, previous_content) == 0) {
        appended = selected->content.substr(previous_bytes);
    }
    bump_revision();
    notify(TranscriptChange{TranscriptChangeKind::ChunkAppended, block_id,
                            std::move(appended), std::move(evicted)});
    return true;
}

bool AgentTranscriptModel::set_status(std::uint64_t block_id,
                                      TranscriptStatus status,
                                      std::string error_digest) {
    TranscriptBlock* selected = mutable_block(block_id);
    if (selected == nullptr || !legal_transition(selected->status, status) ||
        !legal_status(selected->role, status)) {
        return false;
    }
    error_digest = bounded_metadata(error_digest, kMaximumMetadataBytes,
                                    "transcript error digest");
    if (selected->status == status && selected->error_digest == error_digest) {
        return false;
    }
    selected->status = status;
    selected->error_digest = std::move(error_digest);
    bump_revision();
    notify(TranscriptChange{TranscriptChangeKind::HeaderUpdated, block_id, {},
                            {}});
    return true;
}

bool AgentTranscriptModel::set_collapsed(std::uint64_t block_id,
                                         bool collapsed) {
    TranscriptBlock* selected = mutable_block(block_id);
    if (selected == nullptr || selected->collapsed == collapsed) {
        return false;
    }
    selected->collapsed = collapsed;
    bump_revision();
    notify(TranscriptChange{TranscriptChangeKind::BodyUpdated, block_id, {},
                            {}});
    return true;
}

bool AgentTranscriptModel::toggle_collapsed(std::uint64_t block_id) {
    TranscriptBlock* selected = mutable_block(block_id);
    return selected != nullptr && set_collapsed(block_id, !selected->collapsed);
}

void AgentTranscriptModel::clear() {
    if (blocks_.empty()) {
        return;
    }
    blocks_.clear();
    retained_bytes_ = 0;
    retained_lines_ = 0;
    bump_revision();
    notify(TranscriptChange{});
}

std::uint64_t AgentTranscriptModel::add_observer(Observer observer) {
    if (!observer) {
        throw std::invalid_argument(
            "agent transcript observer must be callable");
    }
    if (next_observer_id_ == std::numeric_limits<std::uint64_t>::max()) {
        throw std::overflow_error("agent transcript observer ID exhausted");
    }
    const std::uint64_t id = next_observer_id_++;
    observers_.emplace_back(id, std::move(observer));
    return id;
}

bool AgentTranscriptModel::remove_observer(std::uint64_t id) {
    const auto found = std::find_if(
        observers_.begin(), observers_.end(),
        [id](const auto& candidate) { return candidate.first == id; });
    if (found == observers_.end()) {
        return false;
    }
    observers_.erase(found);
    return true;
}

nlohmann::json AgentTranscriptModel::inspect() const {
    nlohmann::json records = nlohmann::json::array();
    for (const TranscriptBlock& selected : blocks_) {
        records.push_back({
            {"id", selected.id},
            {"role", to_string(selected.role)},
            {"content", selected.content},
            {"timestamp_ms", selected.timestamp_ms},
            {"status", to_string(selected.status)},
            {"collapsed", selected.collapsed},
            {"truncated", selected.truncated},
            {"tool_name", selected.tool_name},
            {"call_id", selected.call_id},
            {"trace_id", selected.trace_id},
            {"error_digest", selected.error_digest},
            {"gap_from", selected.gap_from.has_value()
                             ? nlohmann::json(*selected.gap_from)
                             : nlohmann::json(nullptr)},
            {"gap_to", selected.gap_to.has_value()
                           ? nlohmann::json(*selected.gap_to)
                           : nlohmann::json(nullptr)},
            {"content_available", selected.content_available},
            {"speaker", speaker_json(selected.speaker)},
        });
    }
    return {{"capacity", config_.capacity},
            {"size", blocks_.size()},
            {"revision", revision_},
            {"retained_bytes", retained_bytes_},
            {"retained_lines", retained_lines_},
            {"dropped_blocks", dropped_blocks_},
            {"dropped_bytes", dropped_bytes_},
            {"truncated_blocks", truncated_blocks_},
            {"sequence_gaps", sequence_gaps_},
            {"missing_sequences", missing_sequences_},
            {"blocks", std::move(records)}};
}

nlohmann::json AgentTranscriptModel::persistence_metadata() const {
    nlohmann::json roles = {{"user", 0},
                            {"assistant", 0},
                            {"system", 0},
                            {"tool", 0}};
    nlohmann::json blocks = nlohmann::json::array();
    for (const TranscriptBlock& block : blocks_) {
        const std::string role = std::string(to_string(block.role));
        roles[role] = roles.at(role).get<std::uint64_t>() + 1;
        blocks.push_back({
            {"id", block.id},
            {"role", to_string(block.role)},
            {"timestamp_ms", block.timestamp_ms},
            {"status", to_string(block.status)},
            {"collapsed", block.collapsed},
            {"truncated", block.truncated},
            {"tool_name", block.tool_name},
            {"call_id", block.call_id},
            {"trace_id", block.trace_id},
            {"error_digest", block.error_digest},
            {"gap_from", block.gap_from.has_value()
                             ? nlohmann::json(*block.gap_from)
                             : nlohmann::json(nullptr)},
            {"gap_to", block.gap_to.has_value()
                           ? nlohmann::json(*block.gap_to)
                           : nlohmann::json(nullptr)},
            {"content_available", block.content_available},
        });
    }
    return {{"block_count", blocks_.size()},
            {"roles", std::move(roles)},
            {"dropped_blocks", dropped_blocks_},
            {"dropped_bytes", dropped_bytes_},
            {"truncated_blocks", truncated_blocks_},
            {"sequence_gaps", sequence_gaps_},
            {"missing_sequences", missing_sequences_},
            {"blocks", std::move(blocks)}};
}

nlohmann::json AgentTranscriptModel::persistence_content() const {
    nlohmann::json content = nlohmann::json::array();
    for (const TranscriptBlock& block : blocks_) {
        if (block.content_available) {
            nlohmann::json item = {{"id", block.id},
                                    {"text", block.content}};
            if (block.speaker.has_value()) {
                item["speaker"] = speaker_json(block.speaker);
            }
            content.push_back(std::move(item));
        }
    }
    return content;
}

void AgentTranscriptModel::restore_persistence(
    const nlohmann::json& metadata, const nlohmann::json& content) {
    const std::set<std::string> metadata_keys = {
        "block_count",       "roles",          "dropped_blocks",
        "dropped_bytes",     "truncated_blocks", "sequence_gaps",
        "missing_sequences", "blocks"};
    if (!metadata.is_object() || metadata.size() != metadata_keys.size() ||
        !std::all_of(metadata_keys.begin(), metadata_keys.end(),
                     [&metadata](const std::string& key) {
                         return metadata.contains(key);
                     })) {
        throw std::invalid_argument(
            "agent transcript persistence metadata has invalid shape");
    }
    const auto unsigned_value = [](const nlohmann::json& value,
                                   std::string_view name) -> std::uint64_t {
        if (value.is_number_unsigned()) {
            return value.get<std::uint64_t>();
        }
        if (value.is_number_integer()) {
            const auto selected = value.get<std::int64_t>();
            if (selected >= 0) {
                return static_cast<std::uint64_t>(selected);
            }
        }
        throw std::invalid_argument("agent transcript persistence " +
                                    std::string(name) + " is invalid");
    };
    const nlohmann::json& raw_blocks = metadata.at("blocks");
    if (!raw_blocks.is_array() || raw_blocks.size() > config_.capacity) {
        throw std::invalid_argument(
            "agent transcript persistence blocks exceed the bound");
    }
    if (unsigned_value(metadata.at("block_count"), "block_count") !=
        raw_blocks.size()) {
        throw std::invalid_argument(
            "agent transcript persistence block_count does not match");
    }

    std::map<std::uint64_t, std::string> contents;
    std::map<std::uint64_t, TranscriptSpeaker> speakers;
    if (!content.is_null()) {
        if (!content.is_array() || content.size() > config_.capacity) {
            throw std::invalid_argument(
                "agent transcript persistence content has invalid shape");
        }
        for (const nlohmann::json& item : content) {
            const bool legacy_shape =
                item.is_object() && item.size() == 2 &&
                item.contains("id") && item.contains("text");
            const bool attributed_shape =
                item.is_object() && item.size() == 3 &&
                item.contains("id") && item.contains("text") &&
                item.contains("speaker");
            if (!legacy_shape && !attributed_shape) {
                throw std::invalid_argument(
                    "agent transcript persistence content has invalid shape");
            }
            if (!item.at("text").is_string()) {
                throw std::invalid_argument(
                    "agent transcript persistence content has invalid entry");
            }
            const std::uint64_t id =
                unsigned_value(item.at("id"), "content id");
            const std::string value = item.at("text").get<std::string>();
            const BoundedText bounded = bounded_content(value);
            if (bounded.truncated || bounded.value != value ||
                !contents.emplace(id, value).second) {
                throw std::invalid_argument(
                    "agent transcript persistence content has invalid entry");
            }
            if (!attributed_shape) {
                continue;
            }
            const nlohmann::json& raw_speaker = item.at("speaker");
            const std::set<std::string> speaker_keys = {
                "speaker_id", "label", "kind", "generation"};
            if (!raw_speaker.is_object() ||
                raw_speaker.size() != speaker_keys.size() ||
                !std::all_of(speaker_keys.begin(), speaker_keys.end(),
                              [&raw_speaker](const std::string& key) {
                                  return raw_speaker.contains(key);
                              })) {
                throw std::invalid_argument(
                    "agent transcript persistence content speaker has invalid shape");
            }
            if (!raw_speaker.at("kind").is_string()) {
                throw std::invalid_argument(
                    "agent transcript persistence content speaker kind is invalid");
            }
            const auto kind = speaker_kind_from_string(
                raw_speaker.at("kind").get_ref<const std::string&>());
            if (!kind.has_value()) {
                throw std::invalid_argument(
                    "agent transcript persistence content speaker kind is invalid");
            }
            std::optional<std::uint64_t> generation;
            if (!raw_speaker.at("generation").is_null()) {
                generation = unsigned_value(raw_speaker.at("generation"),
                                            "content.speaker.generation");
            }
            if (!raw_speaker.at("speaker_id").is_string() ||
                !raw_speaker.at("label").is_string()) {
                throw std::invalid_argument(
                    "agent transcript persistence content speaker has invalid shape");
            }
            const std::string speaker_id = bounded_metadata(
                raw_speaker.at("speaker_id").get<std::string>(), 256,
                "transcript speaker ID", false);
            const std::string label = bounded_metadata(
                raw_speaker.at("label").get<std::string>(), 128,
                "transcript speaker label", false);
            if (speaker_id != raw_speaker.at("speaker_id").get<std::string>() ||
                label != raw_speaker.at("label").get<std::string>()) {
                throw std::invalid_argument(
                    "agent transcript persistence content speaker is not sanitized");
            }
            speakers.emplace(id, TranscriptSpeaker{speaker_id, label, *kind,
                                                  generation});
        }
    }

    const std::set<std::string> block_keys = {
        "id",          "role",       "timestamp_ms", "status",
        "collapsed",   "truncated",  "tool_name",    "call_id",
        "trace_id",    "error_digest", "gap_from",   "gap_to",
        "content_available"};
    std::deque<TranscriptBlock> restored;
    std::map<std::string, std::uint64_t> role_counts = {
        {"user", 0}, {"assistant", 0}, {"system", 0}, {"tool", 0}};
    std::uint64_t previous_id = 0;
    std::size_t retained_bytes = 0;
    std::size_t retained_lines = 0;
    for (const nlohmann::json& item : raw_blocks) {
        if (!item.is_object() || item.size() != block_keys.size() ||
            !std::all_of(block_keys.begin(), block_keys.end(),
                         [&item](const std::string& key) {
                             return item.contains(key);
                         })) {
            throw std::invalid_argument(
                "agent transcript persistence block has invalid shape");
        }
        const std::uint64_t id = unsigned_value(item.at("id"), "block id");
        if (id == 0 || id <= previous_id) {
            throw std::invalid_argument(
                "agent transcript persistence block IDs must increase");
        }
        previous_id = id;
        if (!item.at("role").is_string() ||
            !item.at("status").is_string()) {
            throw std::invalid_argument(
                "agent transcript persistence role/status is invalid");
        }
        const auto role = transcript_role_from_string(
            item.at("role").get_ref<const std::string&>());
        const auto status = transcript_status_from_string(
            item.at("status").get_ref<const std::string&>());
        if (!role.has_value() || !status.has_value() ||
            !legal_status(*role, *status)) {
            throw std::invalid_argument(
                "agent transcript persistence role/status is invalid");
        }
        const std::uint64_t timestamp =
            unsigned_value(item.at("timestamp_ms"), "timestamp");
        if (timestamp >
            static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max()) ||
            !item.at("collapsed").is_boolean() ||
            !item.at("truncated").is_boolean() ||
            !item.at("content_available").is_boolean()) {
            throw std::invalid_argument(
                "agent transcript persistence flags or timestamp are invalid");
        }
        const auto clean_string = [](const nlohmann::json& value,
                                     std::size_t maximum,
                                     std::string_view name) {
            if (!value.is_string()) {
                throw std::invalid_argument(
                    "agent transcript persistence metadata must be text");
            }
            const std::string selected = value.get<std::string>();
            if (bounded_metadata(selected, maximum, name) != selected) {
                throw std::invalid_argument(
                    "agent transcript persistence metadata is not sanitized");
            }
            return selected;
        };
        std::string tool_name =
            clean_string(item.at("tool_name"), 256, "tool_name");
        std::string call_id =
            clean_string(item.at("call_id"), 256, "call_id");
        std::string trace_id =
            clean_string(item.at("trace_id"), 256, "trace_id");
        std::string error_digest = clean_string(
            item.at("error_digest"), kMaximumMetadataBytes, "error_digest");
        if (*role == TranscriptRole::Tool) {
            if (tool_name.empty() || call_id.empty()) {
                throw std::invalid_argument(
                    "agent transcript persistence tool metadata is incomplete");
            }
        } else if (!tool_name.empty() || !call_id.empty() ||
                   !trace_id.empty()) {
            throw std::invalid_argument(
                "agent transcript persistence non-tool metadata is invalid");
        }
        std::optional<std::uint64_t> gap_from;
        std::optional<std::uint64_t> gap_to;
        if (*status == TranscriptStatus::InterruptedGap) {
            gap_from = unsigned_value(item.at("gap_from"), "gap_from");
            gap_to = unsigned_value(item.at("gap_to"), "gap_to");
            if (*gap_to < *gap_from) {
                throw std::invalid_argument(
                    "agent transcript persistence gap is unordered");
            }
        } else if (!item.at("gap_from").is_null() ||
                   !item.at("gap_to").is_null()) {
            throw std::invalid_argument(
                "agent transcript persistence non-gap block has gap bounds");
        }
        const bool available = item.at("content_available").get<bool>() &&
                               contents.count(id) != 0;
        std::string value = available ? contents.at(id) : std::string{};
        retained_bytes += available ? value.size() : 0;
        retained_lines += available ? line_count(value) : 0;
        restored.push_back(TranscriptBlock{
            id,
            *role,
            std::move(value),
            static_cast<std::int64_t>(timestamp),
            *status,
            item.at("collapsed").get<bool>(),
            item.at("truncated").get<bool>(),
            std::move(tool_name),
            std::move(call_id),
            std::move(trace_id),
            std::move(error_digest),
            gap_from,
            gap_to,
            available,
            available && speakers.count(id) != 0
                ? speakers.at(id)
                : std::optional<TranscriptSpeaker>(std::nullopt)});
        ++role_counts[std::string(to_string(*role))];
    }
    for (const auto& [id, value] : contents) {
        (void)value;
        if (std::none_of(restored.begin(), restored.end(),
                         [id](const TranscriptBlock& block) {
                             return block.id == id;
                         })) {
            throw std::invalid_argument(
                "agent transcript persistence content has unknown IDs");
        }
    }
    if (retained_bytes > config_.max_total_bytes ||
        retained_lines > config_.max_total_lines) {
        throw std::invalid_argument(
            "agent transcript persistence content exceeds total bounds");
    }
    nlohmann::json expected_roles = nlohmann::json::object();
    for (const auto& [role, count] : role_counts) {
        expected_roles[role] = count;
    }
    if (metadata.at("roles") != expected_roles) {
        throw std::invalid_argument(
            "agent transcript persistence role histogram does not match");
    }
    if (previous_id == std::numeric_limits<std::uint64_t>::max()) {
        throw std::invalid_argument(
            "agent transcript persistence block ID space is exhausted");
    }
    const std::uint64_t dropped_blocks =
        unsigned_value(metadata.at("dropped_blocks"), "dropped_blocks");
    const std::uint64_t dropped_bytes =
        unsigned_value(metadata.at("dropped_bytes"), "dropped_bytes");
    const std::uint64_t truncated_blocks = unsigned_value(
        metadata.at("truncated_blocks"), "truncated_blocks");
    const std::uint64_t sequence_gaps =
        unsigned_value(metadata.at("sequence_gaps"), "sequence_gaps");
    const std::uint64_t missing_sequences = unsigned_value(
        metadata.at("missing_sequences"), "missing_sequences");

    blocks_ = std::move(restored);
    retained_bytes_ = retained_bytes;
    retained_lines_ = retained_lines;
    next_block_id_ = previous_id + 1;
    dropped_blocks_ = dropped_blocks;
    dropped_bytes_ = dropped_bytes;
    truncated_blocks_ = truncated_blocks;
    sequence_gaps_ = sequence_gaps;
    missing_sequences_ = missing_sequences;
    bump_revision();
    notify({});
}

AgentTranscriptStream::AgentTranscriptStream(
    AgentTranscriptModel& model, TranscriptRole role,
    std::int64_t timestamp_ms, std::string tool_name, std::string call_id,
    std::int64_t frame_ms, data::StreamSequencer::Config sequencer,
    std::string trace_id, std::optional<TranscriptSpeaker> speaker)
    : model_(model), role_(role), timestamp_ms_(timestamp_ms),
      tool_name_(std::move(tool_name)), call_id_(std::move(call_id)),
      trace_id_(std::move(trace_id)), speaker_(std::move(speaker)),
      tokens_(data::RecordBuffer(64), frame_ms), sequencer_(sequencer) {
    if (role_ != TranscriptRole::Assistant && role_ != TranscriptRole::Tool) {
        throw std::invalid_argument(
            "agent transcript streams require assistant or tool role");
    }
    active_block_id_ = model_.append_block(
        role_, {}, timestamp_ms_, TranscriptStatus::Streaming, tool_name_,
        call_id_, {}, trace_id_, speaker_);
}

void AgentTranscriptStream::drain_batches() {
    while (!tokens_.buffer().empty()) {
        const nlohmann::json record = tokens_.buffer().front().record;
        tokens_.buffer().consume_oldest(1);
        const auto text_value = record.find("text");
        if (text_value != record.end() && text_value->is_string()) {
            (void)model_.append_chunk(active_block_id_,
                                      text_value->get_ref<const std::string&>());
        }
    }
}

void AgentTranscriptStream::split_for_gap(const nlohmann::json& marker,
                                          std::int64_t now_ms) {
    tokens_.finish(now_ms);
    drain_batches();
    (void)model_.set_status(active_block_id_, TranscriptStatus::Complete);
    model_.append_gap(marker.at("from").get<std::uint64_t>(),
                      marker.at("to").get<std::uint64_t>(), timestamp_ms_);
    active_block_id_ = model_.append_block(
        role_, {}, timestamp_ms_, TranscriptStatus::Streaming, tool_name_,
        call_id_, {}, trace_id_, speaker_);
}

void AgentTranscriptStream::process(std::vector<nlohmann::json> records,
                                    std::int64_t now_ms) {
    for (nlohmann::json& record : records) {
        if (data::is_gap_marker(record)) {
            split_for_gap(record, now_ms);
            continue;
        }
        const auto selected = record.find("text");
        if (selected == record.end() || !selected->is_string()) {
            throw std::invalid_argument(
                "agent transcript token stream record lacks text");
        }
        tokens_.feed(selected->get_ref<const std::string&>(), now_ms);
        drain_batches();
    }
}

void AgentTranscriptStream::feed(std::string_view chunk,
                                 std::uint64_t sequence,
                                 std::int64_t now_ms) {
    if (finished_) {
        throw std::logic_error("cannot feed a finished agent transcript stream");
    }
    process(sequencer_.observe(sequence,
                               nlohmann::json{{"text", std::string(chunk)}}),
            now_ms);
}

bool AgentTranscriptStream::flush_due(std::int64_t now_ms) {
    if (finished_) {
        return false;
    }
    const bool flushed = tokens_.flush_due(now_ms);
    drain_batches();
    return flushed;
}

void AgentTranscriptStream::finish(std::int64_t now_ms,
                                   TranscriptStatus status,
                                   std::string error_digest) {
    if (finished_) {
        return;
    }
    if (status != TranscriptStatus::Complete &&
        status != TranscriptStatus::Failed &&
        status != TranscriptStatus::Cancelled) {
        throw std::invalid_argument(
            "agent transcript stream final status must be terminal");
    }
    process(sequencer_.finish(), now_ms);
    tokens_.finish(now_ms);
    drain_batches();
    if (!model_.set_status(active_block_id_, status,
                           std::move(error_digest))) {
        throw std::logic_error(
            "agent transcript stream could not finalize its active block");
    }
    finished_ = true;
}

void AgentTranscriptStream::cancel(std::int64_t now_ms) {
    finish(now_ms, TranscriptStatus::Cancelled);
}

WidgetConfig AgentTranscript::transcript_config(WidgetConfig config) {
    if (config.type_name == "Widget") {
        config.type_name = "AgentTranscript";
    }
    if (config.style_role.empty()) {
        config.style_role = "agent-transcript";
    }
    config.focusable = true;
    return config;
}

TextBuffer::Config
AgentTranscript::projection_config(const AgentTranscriptConfig& config) {
    TextBuffer::Config value;
    value.max_lines = config.capacity + config.max_total_lines + 1;
    value.max_line_bytes = config.max_block_bytes + kMaximumMetadataBytes;
    return value;
}

AgentTranscript::AgentTranscript(WidgetConfig config,
                                 AgentTranscriptConfig model_config)
    : AgentTranscript(std::move(config),
                      std::make_shared<AgentTranscriptModel>(model_config)) {}

AgentTranscript::AgentTranscript(
    WidgetConfig config, std::shared_ptr<AgentTranscriptModel> owned_model)
    : AgentTranscript(std::move(config), owned_model, *owned_model) {}

AgentTranscript::AgentTranscript(WidgetConfig config,
                                 AgentTranscriptModel& model)
    : AgentTranscript(std::move(config), nullptr, model) {}

AgentTranscript::AgentTranscript(
    WidgetConfig config, std::shared_ptr<AgentTranscriptModel> owned_model,
    AgentTranscriptModel& model)
    : TextView(transcript_config(std::move(config)),
               std::make_shared<TextBuffer>(projection_config(model.config()))),
      owned_model_(std::move(owned_model)), model_(model),
      timestamp_mode_(&properties(), "timestamp_mode", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.initial = "absolute";
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.config_eligible = true;
          declaration.normalize = [](const std::string& value) {
              if (!transcript_timestamp_mode_from_string(value).has_value()) {
                  throw PropertyError(
                      "agent-transcript.timestamp_mode: expected absolute or relative");
              }
              return value;
          };
          return declaration;
      }()),
      persist_content_(&properties(), "persist_content", [enabled = model.config().persist_content] {
          PropertyDeclaration<bool> declaration;
          declaration.initial = enabled;
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.config_eligible = true;
          return declaration;
      }()) {
    timestamp_mode_.add_observer(
        [this](const std::string&, const std::string&) { update_all_headers(); });
    persist_content_.add_observer([this](bool, bool enabled) {
        if (!enabled) {
            persist_content_audited_ = false;
            return;
        }
        audit_persist_content_enabled();
    });
    model_observer_ = model_.add_observer(
        [this](const TranscriptChange& change) { note_model_change(change); });
    rebuild_projection();
    set_follow(true);
    declare_persistence_field(PersistenceField{
        "timestamp_mode", "string", "absolute", Sensitivity::Public, {}});
}

AgentTranscript::~AgentTranscript() {
    detach_transcript_commands();
    transcript_alive_.reset();
    if (model_observer_ != 0) {
        model_.remove_observer(model_observer_);
    }
    // Children subscribe to the owned model; destroy them before the
    // members (owned_model_) die — see AgentGraph's destructor note.
    destroy_children();
}

TranscriptTimestampMode AgentTranscript::timestamp_mode() const noexcept {
    return *transcript_timestamp_mode_from_string(timestamp_mode_.get());
}

void AgentTranscript::set_timestamp_mode(TranscriptTimestampMode mode) {
    if (mode != TranscriptTimestampMode::Absolute &&
        mode != TranscriptTimestampMode::Relative) {
        throw std::invalid_argument(
            "agent transcript timestamp mode must be typed");
    }
    timestamp_mode_.set(to_string(mode));
}

nlohmann::json AgentTranscript::viewport_state() const {
    const nlohmann::json anchor = capture_persistence_field("scroll_anchor");
    const std::uint64_t line_id = anchor.at("line_id").get<std::uint64_t>();
    const auto top = buffer().find_line(line_id);
    nlohmann::json block_id = nullptr;
    if (top.has_value()) {
        for (const TranscriptBlock& block : model_.blocks()) {
            const auto line = header_lines_.find(block.id);
            if (line == header_lines_.end()) {
                break;
            }
            const auto index = buffer().find_line(line->second);
            if (!index.has_value() || *index > *top) {
                break;
            }
            block_id = block.id;
        }
    }
    return {{"anchor_block", std::move(block_id)},
            {"following", following()}};
}

void AgentTranscript::restore_viewport_state(const nlohmann::json& state) {
    if (!state.is_object() || state.size() != 2 ||
        !state.contains("anchor_block") || !state.contains("following") ||
        !state.at("following").is_boolean() ||
        (!state.at("anchor_block").is_null() &&
         !state.at("anchor_block").is_number_unsigned() &&
         !state.at("anchor_block").is_number_integer())) {
        throw std::invalid_argument(
            "agent transcript viewport has invalid shape");
    }
    std::optional<std::uint64_t> requested;
    if (!state.at("anchor_block").is_null()) {
        if (state.at("anchor_block").is_number_integer()) {
            const auto value = state.at("anchor_block").get<std::int64_t>();
            if (value <= 0) {
                throw std::invalid_argument(
                    "agent transcript viewport anchor is invalid");
            }
            requested = static_cast<std::uint64_t>(value);
        } else {
            requested = state.at("anchor_block").get<std::uint64_t>();
            if (*requested == 0) {
                throw std::invalid_argument(
                    "agent transcript viewport anchor is invalid");
            }
        }
    }
    auto line = requested.has_value() ? header_lines_.find(*requested)
                                      : header_lines_.end();
    if (line == header_lines_.end() && !model_.blocks().empty()) {
        line = header_lines_.find(model_.blocks().back().id);
    }
    if (line != header_lines_.end()) {
        TextView::restore_persistence_field(
            "scroll_anchor",
            {{"line_id", line->second}, {"wrap_row", 0}});
    }
    set_follow(state.at("following").get<bool>());
}

std::string AgentTranscript::render_timestamp(
    std::int64_t timestamp_ms, TranscriptTimestampMode mode,
    std::int64_t origin_ms) {
    if (mode == TranscriptTimestampMode::Relative) {
        return "+" + std::to_string(std::max<std::int64_t>(
                         0, timestamp_ms - origin_ms)) +
               "ms";
    }
    const std::time_t seconds = static_cast<std::time_t>(timestamp_ms / 1000);
    std::tm value {};
#if defined(_WIN32)
    (void)::gmtime_s(&value, &seconds);
#else
    (void)::gmtime_r(&seconds, &value);
#endif
    std::ostringstream out;
    out << std::put_time(&value, "%Y-%m-%dT%H:%M:%S") << '.'
        << std::setw(3) << std::setfill('0') << timestamp_ms % 1000 << 'Z';
    return out.str();
}

std::string AgentTranscript::render_header(const TranscriptBlock& block) const {
    const std::int64_t origin =
        model_.empty() ? block.timestamp_ms : model_.blocks().front().timestamp_ms;
    std::string header = "[" + std::to_string(block.id) + "] " +
                         to_string(block.role);
    if (block.role == TranscriptRole::Tool) {
        header += " " + block.tool_name + "#" + block.call_id;
        if (!block.trace_id.empty()) {
            header += " trace=" + block.trace_id;
        }
    }
    if (block.speaker.has_value()) {
        std::string display = block.speaker->label;
        if (duplicate_speaker_labels_.count(block.speaker->label) != 0) {
            const std::string& identifier = block.speaker->speaker_id;
            display +=
                "#" + identifier.substr(identifier.size() < 4
                                            ? 0
                                            : identifier.size() - 4);
        }
        header += " ";
        header += speaker_kind_marker(block.speaker->kind);
        header += " " + display;
    }
    header += " [" + status_label(block.status) + "] " +
              render_timestamp(block.timestamp_ms, timestamp_mode(), origin);
    if (!block.error_digest.empty()) {
        header += " — " + block.error_digest;
    }
    return header;
}

std::string AgentTranscript::render_body(const TranscriptBlock& block) const {
    if (!block.content_available) {
        return "[content unavailable]";
    }
    if (!block.collapsed) {
        return block.content;
    }
    return "… collapsed (" + std::to_string(block.content.size()) +
           " bytes, " +
           std::to_string(1 + static_cast<std::size_t>(std::count(
                                  block.content.begin(), block.content.end(),
                                  '\n'))) +
           " lines)";
}

void AgentTranscript::note_speaker_label(std::uint64_t block_id,
                                          const std::string& label) {
    const auto previous = speaker_labels_.find(block_id);
    if (previous != speaker_labels_.end() && previous->second == label) {
        return;
    }
    if (previous != speaker_labels_.end()) {
        forget_speaker_label(block_id);
    }
    speaker_labels_[block_id] = label;
    const std::size_t count = ++speaker_label_counts_[label];
    if (count >= 2) {
        duplicate_speaker_labels_.insert(label);
    }
}

void AgentTranscript::forget_speaker_label(std::uint64_t block_id) {
    const auto recorded = speaker_labels_.find(block_id);
    if (recorded == speaker_labels_.end()) {
        return;
    }
    const std::string label = recorded->second;
    speaker_labels_.erase(recorded);
    const auto counted = speaker_label_counts_.find(label);
    const std::size_t count = counted->second - 1;
    if (count != 0) {
        counted->second = count;
    } else {
        speaker_label_counts_.erase(counted);
    }
    if (count < 2) {
        duplicate_speaker_labels_.erase(label);
    }
}

void AgentTranscript::append_projection(const TranscriptBlock& block) {
    if (!header_lines_.empty() || !buffer().empty()) {
        buffer().append_bytes("\n");
    }
    const std::uint64_t header = buffer().back().id;
    header_lines_[block.id] = header;
    if (block.speaker.has_value()) {
        note_speaker_label(block.id, block.speaker->label);
    }
    buffer().append_bytes(render_header(block));
    buffer().append_bytes("\n");
    buffer().append_bytes(render_body(block));
}

void AgentTranscript::rebuild_projection() {
    header_lines_.clear();
    speaker_labels_.clear();
    speaker_label_counts_.clear();
    duplicate_speaker_labels_.clear();
    buffer().set_text("");
    for (const TranscriptBlock& block : model_.blocks()) {
        append_projection(block);
    }
}

void AgentTranscript::update_header(std::uint64_t block_id) {
    const TranscriptBlock* selected = model_.block(block_id);
    const auto line = header_lines_.find(block_id);
    if (selected == nullptr || line == header_lines_.end()) {
        return;
    }
    const auto index = buffer().find_line(line->second);
    if (!index.has_value()) {
        rebuild_projection();
        return;
    }
    const std::size_t length =
        text::grapheme_count(buffer().plain_line(*index));
    (void)buffer().replace({line->second, 0}, {line->second, length},
                           render_header(*selected));
}

void AgentTranscript::update_body(std::uint64_t block_id) {
    const TranscriptBlock* selected = model_.block(block_id);
    const auto line = header_lines_.find(block_id);
    if (selected == nullptr || line == header_lines_.end()) {
        return;
    }
    const auto header_index = buffer().find_line(line->second);
    if (!header_index.has_value()) {
        rebuild_projection();
        return;
    }
    std::size_t end_index = buffer().size() - 1;
    const auto block_it = std::find_if(
        model_.blocks().begin(), model_.blocks().end(),
        [block_id](const TranscriptBlock& value) { return value.id == block_id; });
    if (block_it != model_.blocks().end()) {
        const auto next = std::next(block_it);
        if (next != model_.blocks().end()) {
            const auto next_line = header_lines_.find(next->id);
            if (next_line != header_lines_.end()) {
                const auto next_index = buffer().find_line(next_line->second);
                if (next_index.has_value() && *next_index > *header_index) {
                    end_index = *next_index - 1;
                }
            }
        }
    }
    const std::size_t header_length =
        text::grapheme_count(buffer().plain_line(*header_index));
    const std::size_t end_length =
        text::grapheme_count(buffer().plain_line(end_index));
    (void)buffer().replace({line->second, header_length},
                           {buffer().line(end_index).id, end_length},
                           "\n" + render_body(*selected));
}

void AgentTranscript::apply_evictions(
    const std::vector<std::uint64_t>& evicted) {
    for (const std::uint64_t id : evicted) {
        header_lines_.erase(id);
        forget_speaker_label(id);
    }
    if (evicted.empty() || model_.empty()) {
        return;
    }
    for (const TranscriptBlock& retained : model_.blocks()) {
        const auto header = header_lines_.find(retained.id);
        if (header == header_lines_.end()) {
            continue;
        }
        const auto index = buffer().find_line(header->second);
        if (index.has_value()) {
            (void)buffer().consume_front_lines(*index);
            return;
        }
    }
    header_lines_.clear();
    buffer().set_text("");
}

void AgentTranscript::note_model_change(const TranscriptChange& change) {
    if (change.kind == TranscriptChangeKind::Reset) {
        rebuild_projection();
        return;
    }
    const bool evicted_speaker =
        std::any_of(change.evicted_block_ids.begin(),
                    change.evicted_block_ids.end(),
                    [this](std::uint64_t id) {
                        return speaker_labels_.count(id) != 0;
                    });
    apply_evictions(change.evicted_block_ids);
    if (!change.evicted_block_ids.empty() &&
        (timestamp_mode() == TranscriptTimestampMode::Relative ||
         evicted_speaker)) {
        update_all_headers();
    }
    if (change.kind == TranscriptChangeKind::BlockAppended) {
        for (const TranscriptBlock& block : model_.blocks()) {
            if (block.id != change.block_id &&
                header_lines_.find(block.id) == header_lines_.end()) {
                rebuild_projection();
                return;
            }
        }
        const TranscriptBlock* selected = model_.block(change.block_id);
        if (selected != nullptr) {
            if (selected->speaker.has_value()) {
                note_speaker_label(selected->id, selected->speaker->label);
                if (speaker_label_counts_[selected->speaker->label] >= 2) {
                    update_all_headers();
                }
            }
            append_projection(*selected);
        }
        return;
    }
    if (change.kind == TranscriptChangeKind::HeaderUpdated) {
        update_header(change.block_id);
        return;
    }
    if (change.kind == TranscriptChangeKind::BodyUpdated) {
        update_body(change.block_id);
        return;
    }
    const TranscriptBlock* selected = model_.block(change.block_id);
    if (selected == nullptr) {
        return;
    }
    if (selected == &model_.blocks().back() && !selected->collapsed &&
        !change.appended_text.empty()) {
        buffer().append_bytes(change.appended_text);
    } else {
        update_body(change.block_id);
    }
}

void AgentTranscript::update_all_headers() {
    for (const TranscriptBlock& block : model_.blocks()) {
        update_header(block.id);
    }
}

std::vector<std::string> AgentTranscript::style_parts() const {
    std::vector<std::string> parts = TextView::style_parts();
    const std::vector<std::string> transcript = {
        "role-user",       "role-assistant", "role-system", "role-tool",
        "status-pending",  "status-streaming", "status-complete",
        "status-failed",   "status-cancelled", "status-interrupted-gap",
        "collapsed",      "speaker-owner",   "speaker-persona",
        "speaker-delegated", "speaker-tool"};
    parts.insert(parts.end(), transcript.begin(), transcript.end());
    return parts;
}

nlohmann::json
AgentTranscript::accessibility_block(const TranscriptBlock& block) const {
    nlohmann::json record = {
        {"role", "article"},
        {"label", std::string(to_string(block.role)) + " " +
                  to_string(block.status)},
        {"block_id", block.id},
        {"content", block.collapsed || !block.content_available
                        ? render_body(block)
                        : block.content},
        {"content_available", block.content_available},
    };
    if (block.speaker.has_value()) {
        record["label"] = block.speaker->label + " (" +
                           to_string(block.speaker->kind) + ") " +
                           to_string(block.role) + " " +
                           to_string(block.status);
        record["speaker_id"] = block.speaker->speaker_id;
    }
    return record;
}

nlohmann::json AgentTranscript::inspect() const {
    nlohmann::json out = TextView::inspect();
    out["agent_transcript"] = model_.inspect();
    out["agent_transcript"]["timestamp_mode"] = timestamp_mode_.get();
    nlohmann::json accessible = nlohmann::json::array();
    for (const TranscriptBlock& block : model_.blocks()) {
        accessible.push_back(accessibility_block(block));
    }
    out["accessibility"] = {{"role", "log"},
                            {"read_only", true},
                            {"blocks", std::move(accessible)}};
    return out;
}

void AgentTranscript::register_transcript_commands() {
    if (tree() == nullptr || tree()->command_registry() == nullptr) {
        return;
    }
    transcript_commands_ = tree()->command_registry();
    if (!transcript_commands_->is_registered("transcript.block.toggle")) {
        transcript_commands_->register_command(
            "transcript.block.toggle", "Toggle transcript block",
            {{"block_id", commands::ArgKind::Integer, true}});
    }
    if (!transcript_commands_->is_registered("transcript.timestamps.toggle")) {
        transcript_commands_->register_command(
            "transcript.timestamps.toggle", "Toggle transcript timestamps");
    }
    const std::weak_ptr<int> guard = transcript_alive_;
    transcript_command_handlers_.push_back(transcript_commands_->add_handler(
        "transcript.block.toggle", commands::HandlerTier::WidgetLocal,
        std::string(id()), nullptr,
        [this, guard](const commands::CommandContext& context) {
            if (guard.expired()) {
                return commands::CommandResult::failed(
                    "agent transcript was destroyed");
            }
            const std::int64_t requested =
                context.args.value<std::int64_t>("block_id", -1);
            if (requested < 0 ||
                !model_.toggle_collapsed(static_cast<std::uint64_t>(requested))) {
                return commands::CommandResult::failed(
                    "agent-transcript.toggle: unknown block");
            }
            return commands::CommandResult::completed();
        }));
    transcript_command_handlers_.push_back(transcript_commands_->add_handler(
        "transcript.timestamps.toggle", commands::HandlerTier::WidgetLocal,
        std::string(id()), nullptr,
        [this, guard](const commands::CommandContext&) {
            if (guard.expired()) {
                return commands::CommandResult::failed(
                    "agent transcript was destroyed");
            }
            set_timestamp_mode(timestamp_mode() ==
                                       TranscriptTimestampMode::Absolute
                                   ? TranscriptTimestampMode::Relative
                                   : TranscriptTimestampMode::Absolute);
            return commands::CommandResult::completed(
                {{"timestamp_mode", to_string(timestamp_mode())}});
        }));
}

void AgentTranscript::detach_transcript_commands() {
    if (transcript_commands_ != nullptr) {
        for (const std::uint64_t id : transcript_command_handlers_) {
            transcript_commands_->remove_handler(id);
        }
    }
    transcript_command_handlers_.clear();
    transcript_commands_ = nullptr;
}

void AgentTranscript::audit_persist_content_enabled() {
    WidgetTree* owner = tree();
    if (owner == nullptr || persist_content_audited_) {
        return;
    }
    control::AuditLog* audit = owner->operator_audit_log();
    if (audit == nullptr) {
        return;
    }
    control::AuditEntry entry;
    entry.session_id = "internal";
    entry.adapter = "host";
    entry.client_identity = control::internal_audit_identity();
    entry.trace_id = "transcript-persistence-" + std::string(id()) + "-" +
                     std::to_string(++persist_content_audit_sequence_);
    entry.event = "operation.invoke";
    entry.status = "completed";
    entry.payload = nlohmann::json{{"persist_content", true}};
    entry.operation = "transcript.persistence.enable";
    entry.target = address();
    audit->append(std::move(entry));
    persist_content_audited_ = true;
}

void AgentTranscript::on_mount() {
    TextView::on_mount();
    register_transcript_commands();
    if (persist_content()) {
        audit_persist_content_enabled();
    }
}

void AgentTranscript::on_unmount() {
    detach_transcript_commands();
    TextView::on_unmount();
}

} // namespace avui::widgets
