// Agent prompt composer (`agent-composer`) — file 09 §10.2.2,
// AVUI-AGT-006…008 and the optional adapter portion of AVUI-AGT-022.
//
// The widget is an ordinary TextArea specialization. Executable hooks are
// runtime-only, stable-name registrations; declarative documents can select
// names but can never serialize a callback.
#pragma once

#include <atomic>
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

#include <avui/runtime/scheduler.hpp>
#include <avui/widget/property.hpp>
#include <avui/widgets/text_area.hpp>

namespace avui {
class RuntimeSession;
}

namespace avui::widgets {

inline constexpr std::size_t kDefaultComposerHistoryCapacity = 500;
inline constexpr std::size_t kDefaultComposerUndoCapacity = 100;
inline constexpr std::size_t kDefaultComposerUndoBytes = 8u << 20;
inline constexpr std::size_t kDefaultComposerPasteBytes = 256u << 10;
inline constexpr std::int64_t kDefaultComposerCompletionBudgetMs = 200;
inline constexpr std::size_t kDefaultComposerCompletionCandidates = 200;
inline constexpr std::int64_t kDefaultComposerSubmissionTimeoutMs = 30000;
inline constexpr std::size_t kMaximumComposerPasteBytes = (1u << 20) - 1;

struct AgentComposerConfig {
    std::size_t history_capacity = kDefaultComposerHistoryCapacity;
    std::size_t undo_capacity = kDefaultComposerUndoCapacity;
    std::size_t undo_bytes = kDefaultComposerUndoBytes;
    std::size_t max_paste_bytes = kDefaultComposerPasteBytes;
    std::int64_t completion_budget_ms = kDefaultComposerCompletionBudgetMs;
    std::size_t completion_candidates = kDefaultComposerCompletionCandidates;
    std::int64_t submission_timeout_ms = kDefaultComposerSubmissionTimeoutMs;
    std::string completion_adapter;
    std::string highlight_transform;
    bool persist_history = true;
    bool persist_draft = false;
};

struct PromptTemplateAsset {
    std::string name;
    std::string text;
    std::vector<std::string> parameters;
};

class PromptTemplateRegistry {
  public:
    bool add(PromptTemplateAsset asset, std::string* error = nullptr);
    bool remove(std::string_view name);
    const PromptTemplateAsset* lookup(std::string_view name) const;
    std::optional<std::string> expand(std::string_view name,
                                      const nlohmann::json& parameters,
                                      std::string* error = nullptr) const;
    std::vector<std::string> names() const;

  private:
    std::map<std::string, PromptTemplateAsset, std::less<>> assets_;
};

struct AgentCompletionCandidate {
    std::string insert_text;
    std::string display;
    std::string detail;
};

struct AgentCompletionRequest {
    std::uint64_t id = 0;
    std::string text;
    TextLocation cursor;
    std::int64_t budget_ms = kDefaultComposerCompletionBudgetMs;
    std::size_t candidate_limit = kDefaultComposerCompletionCandidates;
};

struct AgentCompletionResult {
    bool ok = true;
    std::vector<AgentCompletionCandidate> candidates;
    std::string error;

    static AgentCompletionResult
    success(std::vector<AgentCompletionCandidate> values);
    static AgentCompletionResult failure(std::string error);
};

class AgentCompletionRegistry {
  public:
    using Sink = std::function<void(AgentCompletionResult)>;
    using Cancel = std::function<void()>;
    // Adapters must start non-blocking work and return promptly. The returned
    // cancellation callback must prevent any later sink invocation once it
    // returns. Empty cancellation is valid for an already-completed request.
    using Adapter = std::function<Cancel(const AgentCompletionRequest&, Sink)>;

    struct Registration {
        std::string name;
        std::string provider_id;
        Adapter adapter;
    };

    bool add(Registration registration, std::string* error = nullptr);
    bool remove(std::string_view name);
    const Registration* lookup(std::string_view name) const;
    std::vector<std::string> names() const;

  private:
    std::map<std::string, Registration, std::less<>> adapters_;
};

// The service contract explicitly owns managed terminal suspension. Runtime
// hosts provide a forwarding implementation around RuntimeSession::suspend_for;
// direct embedders may provide the same contract themselves.
class ComposerExternalEditorService {
  public:
    virtual ~ComposerExternalEditorService() = default;
    virtual std::optional<std::string> edit(std::string_view draft) = 0;
};

class CallbackComposerExternalEditor final
    : public ComposerExternalEditorService {
  public:
    using Callback =
        std::function<std::optional<std::string>(std::string_view)>;
    explicit CallbackComposerExternalEditor(Callback callback);
    std::optional<std::string> edit(std::string_view draft) override;

  private:
    Callback callback_;
};

// Ready-made direct-embedding adapter. Runtime hosts may instead inject a
// callback service whose implementation closes over a session created later.
class ManagedComposerExternalEditor final
    : public ComposerExternalEditorService {
  public:
    using Callback =
        std::function<std::optional<std::string>(std::string_view)>;
    ManagedComposerExternalEditor(RuntimeSession& session, Callback callback);
    std::optional<std::string> edit(std::string_view draft) override;

  private:
    RuntimeSession& session_;
    Callback callback_;
};

struct ComposerPasteRegion {
    TextLocation begin;
    TextLocation end;
    bool bracketed = false;
    bool transport_truncated = false;
    std::size_t source_bytes = 0;
};

class AgentComposer final : public TextArea {
  public:
    using SubmissionDone = std::function<void(bool, std::string)>;
    using SubmissionCancel = std::function<void()>;
    using SubmissionHandler =
        std::function<SubmissionCancel(std::string, SubmissionDone)>;

    explicit AgentComposer(WidgetConfig config,
                           AgentComposerConfig composer = {});
    ~AgentComposer() override;

    const std::deque<std::string>& history() const noexcept { return history_; }
    bool persist_history() const noexcept { return persist_history_.get(); }
    bool persist_draft() const noexcept { return persist_draft_.get(); }
    bool draft_restored() const noexcept { return draft_restored_; }
    bool history_previous();
    bool history_next();
    std::size_t import_history(const std::vector<std::string>& entries);

    nlohmann::json
    capture_persistence_field(std::string_view key) const override;
    void restore_persistence_field(std::string_view key,
                                   const nlohmann::json& value) override;

    bool undo();
    bool redo();
    std::size_t undo_depth() const noexcept { return undo_.size(); }
    std::size_t redo_depth() const noexcept { return redo_.size(); }

    bool request_completion();
    bool apply_completion(std::size_t index);
    void cancel_completion();
    bool completion_pending() const noexcept {
        return pending_completion_id_.has_value();
    }
    const std::vector<AgentCompletionCandidate>& completion_candidates() const {
        return completion_candidates_;
    }

    bool expand_template(
        std::string_view name,
        const nlohmann::json& parameters = nlohmann::json::object());
    bool open_external_editor();

    bool submit();
    bool cancel_or_clear();
    bool submission_pending() const noexcept { return submission_pending_; }
    void set_submission_handler(SubmissionHandler handler) {
        submission_handler_ = std::move(handler);
    }

    bool paste(std::string text, bool bracketed = false,
               bool transport_truncated = false, std::size_t source_bytes = 0);
    const std::optional<ComposerPasteRegion>& paste_region() const {
        return paste_region_;
    }
    std::uint64_t rejected_pastes() const noexcept { return rejected_pastes_; }
    std::uint64_t stripped_paste_codepoints() const noexcept {
        return stripped_paste_codepoints_;
    }

    std::vector<std::string> style_parts() const override;
    nlohmann::json inspect() const override;
    void on_paint(Painter& painter) const override;
    void on_mount() override;
    void on_unmount() override;

  protected:
    void on_text_will_change() override;
    void on_text_did_change() override;
    void on_text_change_cancelled() override;
    bool paste_text(std::string text, bool bracketed, bool transport_truncated,
                    std::size_t source_bytes) override;
    bool use_direct_key_handler() const override { return false; }
    bool extra_marked_location(std::uint64_t line_id,
                               std::size_t grapheme) const override;
    Style extra_marked_style() const override;

  private:
    struct Snapshot {
        std::string text;
        std::size_t cursor_line = 0;
        std::size_t cursor_grapheme = 0;
        std::optional<std::size_t> anchor_line;
        std::size_t anchor_grapheme = 0;

        std::size_t bytes() const noexcept { return text.size(); }
        bool operator==(const Snapshot& other) const;
    };

    static WidgetConfig composer_config(WidgetConfig config);
    static AgentComposerConfig validate_config(AgentComposerConfig config);
    static bool default_key(events::EventContext& context);

    Snapshot snapshot() const;
    void restore(const Snapshot& value);
    void push_undo(Snapshot value);
    void trim_undo();
    void trim_history();
    void reset_history_navigation();
    bool recall_history(std::string value);

    std::optional<std::string> sanitize_paste(std::string_view text,
                                              bool transport_truncated,
                                              std::size_t source_bytes);
    void mark_paste_region(TextLocation begin, bool bracketed,
                           bool transport_truncated, std::size_t source_bytes);
    void apply_highlight_transform();

    void finish_completion(std::uint64_t request_id,
                           AgentCompletionResult result);
    void finish_submission(std::uint64_t request_id, bool ok,
                           std::string error);
    void cancel_submission();
    void register_composer_commands();
    void detach_composer_services();

    Property<std::int64_t> history_capacity_;
    Property<std::int64_t> undo_capacity_;
    Property<std::int64_t> undo_bytes_;
    Property<std::int64_t> max_paste_bytes_;
    Property<std::int64_t> completion_budget_ms_;
    Property<std::int64_t> completion_limit_;
    Property<std::string> completion_adapter_;
    Property<std::string> highlight_transform_;
    Property<bool> persist_history_;
    Property<bool> persist_draft_;

    std::deque<std::string> history_;
    std::optional<std::size_t> history_index_;
    std::string history_scratch_;
    std::deque<Snapshot> undo_;
    std::deque<Snapshot> redo_;
    std::size_t undo_size_bytes_ = 0;
    std::optional<Snapshot> pending_snapshot_;
    bool suppress_undo_ = false;
    bool draft_restored_ = false;

    const AgentCompletionRegistry* completions_ = nullptr;
    const PromptTemplateRegistry* templates_ = nullptr;
    ComposerExternalEditorService* editor_ = nullptr;
    Scheduler* scheduler_ = nullptr;
    std::optional<std::uint64_t> pending_completion_id_;
    Scheduler::TimerId completion_timer_ = 0;
    AgentCompletionRegistry::Cancel completion_cancel_;
    std::vector<AgentCompletionCandidate> completion_candidates_;
    std::uint64_t next_completion_id_ = 0;
    std::atomic<std::uint64_t> dropped_completion_results_{0};

    SubmissionHandler submission_handler_;
    SubmissionCancel submission_cancel_;
    std::int64_t submission_timeout_ms_ = kDefaultComposerSubmissionTimeoutMs;
    Scheduler::TimerId submission_timer_ = 0;
    bool submission_pending_ = false;
    std::uint64_t pending_submission_id_ = 0;
    std::uint64_t next_submission_id_ = 0;
    std::string pending_submission_draft_;
    std::atomic<std::uint64_t> submission_timeouts_{0};
    std::atomic<std::uint64_t> dropped_submission_results_{0};

    std::optional<ComposerPasteRegion> paste_region_;
    std::uint64_t rejected_pastes_ = 0;
    std::uint64_t stripped_paste_codepoints_ = 0;

    commands::CommandRegistry* composer_commands_ = nullptr;
    std::vector<std::uint64_t> composer_command_handlers_;
    std::shared_ptr<int> composer_alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
