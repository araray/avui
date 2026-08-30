// Agent diff/patch viewer (`agent-diff-view`) — file 09 §10.3.3,
// AVUI-AGT-014. A bounded unified-diff model is projected into ordinary
// TextViews; the widget itself has no filesystem mutation path.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/commands/commands.hpp>
#include <avui/widget/property.hpp>
#include <avui/widgets/text_view.hpp>

namespace avui::widgets {

inline constexpr std::size_t kDefaultDiffMaxHunks = 10000;
inline constexpr std::size_t kDefaultDiffMaxLines = 100000;
inline constexpr std::size_t kDefaultDiffMaxBytes = 16 * 1024 * 1024;
inline constexpr std::size_t kDefaultDiffMaxLineBytes = 64 * 1024;
inline constexpr std::size_t kDefaultDiffProjectionHunks = 3;
inline constexpr std::size_t kDefaultDiffProjectionLines = 4096;
inline constexpr std::size_t kDefaultDiffContextLines = 3;

enum class DiffViewMode : std::uint8_t { Inline, SideBySide };
const char* to_string(DiffViewMode mode) noexcept;
std::optional<DiffViewMode>
diff_view_mode_from_string(std::string_view value) noexcept;

enum class DiffLineKind : std::uint8_t {
    Context,
    Added,
    Removed,
    Metadata,
    Fold,
};
const char* to_string(DiffLineKind kind) noexcept;

struct AgentDiffViewConfig {
    std::size_t max_hunks = kDefaultDiffMaxHunks;
    std::size_t max_lines = kDefaultDiffMaxLines;
    std::size_t max_total_bytes = kDefaultDiffMaxBytes;
    std::size_t max_line_bytes = kDefaultDiffMaxLineBytes;
    std::size_t projection_hunks = kDefaultDiffProjectionHunks;
    std::size_t max_projection_lines = kDefaultDiffProjectionLines;
    std::size_t context_lines = kDefaultDiffContextLines;
};

struct DiffChangedSpan {
    std::size_t start = 0;
    std::size_t end = 0;
};

struct DiffLine {
    DiffLineKind kind = DiffLineKind::Context;
    std::string text;
    std::optional<std::uint64_t> old_line;
    std::optional<std::uint64_t> new_line;
    std::optional<DiffChangedSpan> changed_span;
    bool truncated = false;
};

struct DiffHunk {
    std::uint64_t id = 0;
    std::string old_path;
    std::string new_path;
    std::string header;
    std::uint64_t old_start = 0;
    std::uint64_t old_count = 0;
    std::uint64_t new_start = 0;
    std::uint64_t new_count = 0;
    std::vector<DiffLine> lines;
};

class AgentDiffModel {
  public:
    using Observer = std::function<void()>;

    explicit AgentDiffModel(AgentDiffViewConfig config = {});

    const AgentDiffViewConfig& config() const noexcept { return config_; }
    const std::vector<DiffHunk>& hunks() const noexcept { return hunks_; }
    const DiffHunk* hunk(std::size_t index) const noexcept;
    std::size_t retained_hunks() const noexcept { return hunks_.size(); }
    std::uint64_t total_hunks() const noexcept { return total_hunks_; }
    std::size_t retained_lines() const noexcept { return retained_lines_; }
    std::size_t retained_bytes() const noexcept { return retained_bytes_; }
    std::uint64_t dropped_hunks() const noexcept { return dropped_hunks_; }
    std::uint64_t dropped_lines() const noexcept { return dropped_lines_; }
    std::uint64_t truncated_lines() const noexcept { return truncated_lines_; }
    bool truncated() const noexcept { return truncated_; }
    std::uint64_t revision() const noexcept { return revision_; }
    const std::string& diff_id() const noexcept { return diff_id_; }
    const std::string& trace_id() const noexcept { return trace_id_; }

    // Parses unified diff text in one pass. Input storage stays caller-owned;
    // only the configured bounded representation crosses into the model.
    bool load_unified(std::string_view source, std::string diff_id,
                      std::string trace_id, std::string* error = nullptr);
    void clear();
    std::string export_unified() const;

    std::uint64_t add_observer(Observer observer);
    bool remove_observer(std::uint64_t id);
    nlohmann::json inspect() const;

  private:
    struct ParsedHeader {
        std::uint64_t old_start = 0;
        std::uint64_t old_count = 0;
        std::uint64_t new_start = 0;
        std::uint64_t new_count = 0;
    };

    static std::optional<ParsedHeader> parse_hunk_header(std::string_view line);
    static void compute_changed_spans(DiffHunk& hunk);
    std::pair<std::string, bool> bounded_line(std::string_view value) const;
    bool can_retain(std::size_t bytes) const noexcept;
    void changed();

    AgentDiffViewConfig config_;
    std::vector<DiffHunk> hunks_;
    std::size_t retained_lines_ = 0;
    std::size_t retained_bytes_ = 0;
    std::uint64_t total_hunks_ = 0;
    std::uint64_t dropped_hunks_ = 0;
    std::uint64_t dropped_lines_ = 0;
    std::uint64_t truncated_lines_ = 0;
    bool truncated_ = false;
    std::uint64_t next_hunk_id_ = 1;
    std::uint64_t revision_ = 0;
    std::string diff_id_;
    std::string trace_id_;
    std::uint64_t next_observer_id_ = 1;
    std::vector<std::pair<std::uint64_t, Observer>> observers_;
};

struct DiffReviewRequest {
    std::string diff_id;
    std::string trace_id;
    std::string preview;
    std::uint64_t hunk_count = 0;
};

// Host-owned approval route. Implementations must create/raise the ordinary
// approval overlay and only perform writes after its decision. The viewer has
// no direct filesystem API and fails closed when this seam is absent.
class DiffReviewActionService {
  public:
    virtual ~DiffReviewActionService() = default;
    virtual bool can_apply(const DiffReviewRequest& request,
                           const commands::CommandContext& context) const = 0;
    virtual bool can_reject(const DiffReviewRequest& request,
                            const commands::CommandContext& context) const = 0;
    virtual commands::CommandResult
    request_apply_approval(const DiffReviewRequest& request,
                           const commands::CommandContext& context) = 0;
    virtual commands::CommandResult
    request_reject_approval(const DiffReviewRequest& request,
                            const commands::CommandContext& context) = 0;
};

class AgentDiffView final : public DataWidget {
  public:
    explicit AgentDiffView(WidgetConfig config,
                           AgentDiffViewConfig model_config = {});
    AgentDiffView(WidgetConfig config, AgentDiffModel& model);
    ~AgentDiffView() override;

    AgentDiffModel& model() noexcept { return model_; }
    const AgentDiffModel& model() const noexcept { return model_; }
    DiffViewMode mode() const noexcept;
    void set_mode(DiffViewMode mode);
    std::size_t current_hunk_index() const noexcept { return current_hunk_; }
    bool next_hunk();
    bool previous_hunk();
    bool select_hunk(std::size_t index);
    bool scroll_rows(std::int64_t delta);
    bool scroll_pages(std::int64_t pages);
    std::size_t materialized_hunks() const noexcept {
        return materialized_hunks_;
    }
    std::size_t materialized_rows() const noexcept {
        return materialized_rows_;
    }
    const TextView& inline_view() const noexcept { return *inline_; }
    const TextView& old_view() const noexcept { return *old_; }
    const TextView& new_view() const noexcept { return *new_; }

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
    struct ProjectedLine {
        std::string text;
        std::string line_class;
        std::vector<TextDecorationSpan> spans;
    };

    AgentDiffView(WidgetConfig config,
                  std::shared_ptr<AgentDiffModel> owned_model);
    AgentDiffView(WidgetConfig config,
                  std::shared_ptr<AgentDiffModel> owned_model,
                  AgentDiffModel& model);
    static WidgetConfig diff_config(WidgetConfig config);
    static std::vector<DiffLine> folded_lines(const DiffHunk& hunk,
                                              std::size_t context_lines,
                                              std::size_t max_output);
    static std::string numbered(std::optional<std::uint64_t> number,
                                std::string_view text);
    static std::size_t prefix_graphemes(std::string_view prefix);
    void rebuild_projection();
    void project_inline(const std::vector<const DiffHunk*>& hunks);
    void project_side_by_side(const std::vector<const DiffHunk*>& hunks);
    static void assign_projection(TextView& view,
                                  const std::vector<ProjectedLine>& rows);
    DiffReviewRequest request() const;
    commands::CommandResult act(bool apply,
                                const commands::CommandContext& context);
    void register_commands();
    void detach_services();

    std::shared_ptr<AgentDiffModel> owned_model_;
    AgentDiffModel& model_;
    std::shared_ptr<TextBuffer> inline_buffer_;
    std::shared_ptr<TextBuffer> old_buffer_;
    std::shared_ptr<TextBuffer> new_buffer_;
    TextView* inline_ = nullptr;
    TextView* old_ = nullptr;
    TextView* new_ = nullptr;
    Property<std::string> mode_;
    std::size_t current_hunk_ = 0;
    std::size_t materialized_hunks_ = 0;
    std::size_t materialized_rows_ = 0;
    std::uint64_t model_observer_ = 0;
    commands::CommandRegistry* commands_ = nullptr;
    DiffReviewActionService* actions_ = nullptr;
    std::vector<std::uint64_t> command_handlers_;
    std::shared_ptr<int> alive_ = std::make_shared<int>(0);
};

} // namespace avui::widgets
