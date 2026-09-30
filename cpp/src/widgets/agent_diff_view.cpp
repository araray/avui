#include <avui/widgets/agent_diff_view.hpp>

#include <algorithm>
#include <charconv>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <utility>

#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaximumHunks = 100000;
constexpr std::size_t kMaximumLines = 1000000;
constexpr std::size_t kMaximumBytes = 256 * 1024 * 1024;
constexpr std::size_t kMaximumLineBytes = 4 * 1024 * 1024;
constexpr std::size_t kMaximumProjectionHunks = 25;
constexpr std::size_t kMaximumProjectionLines = 50000;
constexpr std::size_t kMaximumContextLines = 1000;
constexpr std::size_t kMaximumIdentityBytes = 4096;
constexpr std::string_view kTruncatedMarker = "â¦ [line truncated]";

WidgetConfig child_config(std::string id, std::string role) {
    WidgetConfig config;
    config.id = std::move(id);
    config.type_name = "TextView";
    config.style_role = std::move(role);
    config.focusable = false;
    return config;
}

// Projection panes deliberately do not attach TextView's independent input
// and command handlers. All scrolling is owned by AgentDiffView, so paired
// panes cannot drift through a wheel event or a generic view command.
class DiffPane final : public TextView {
  public:
    DiffPane(WidgetConfig config, std::shared_ptr<TextBuffer> buffer)
        : TextView(std::move(config), std::move(buffer)) {}

    void on_mount() override {}
    void on_unmount() override {}
};

std::string_view strip_cr(std::string_view value) {
    if (!value.empty() && value.back() == '\r') {
        value.remove_suffix(1);
    }
    return value;
}

bool parse_unsigned(std::string_view value, std::size_t& cursor,
                    std::uint64_t& output) {
    const std::size_t begin = cursor;
    while (cursor < value.size() && value[cursor] >= '0' &&
           value[cursor] <= '9') {
        ++cursor;
    }
    if (cursor == begin) {
        return false;
    }
    const char* first = value.data() + begin;
    const char* last = value.data() + cursor;
    const auto parsed = std::from_chars(first, last, output);
    return parsed.ec == std::errc{} && parsed.ptr == last;
}

std::string path_from_header(std::string_view line) {
    if (line.size() >= 4) {
        line.remove_prefix(4);
    }
    const std::size_t tab = line.find('\t');
    if (tab != std::string_view::npos) {
        line = line.substr(0, tab);
    }
    return text::sanitize(line);
}

std::string grapheme_prefix(std::string_view value, std::size_t count) {
    const auto clusters = text::grapheme_clusters(value);
    if (count >= clusters.size()) {
        return std::string(value);
    }
    if (count == 0) {
        return {};
    }
    const auto& last = clusters[count - 1];
    return std::string(value.substr(0, last.byte_offset + last.byte_length));
}

std::pair<DiffChangedSpan, DiffChangedSpan>
changed_pair(std::string_view old_value, std::string_view new_value) {
    const auto old_clusters = text::grapheme_clusters(old_value);
    const auto new_clusters = text::grapheme_clusters(new_value);
    std::size_t prefix = 0;
    while (prefix < old_clusters.size() && prefix < new_clusters.size() &&
           old_value.substr(old_clusters[prefix].byte_offset,
                            old_clusters[prefix].byte_length) ==
               new_value.substr(new_clusters[prefix].byte_offset,
                                new_clusters[prefix].byte_length)) {
        ++prefix;
    }
    std::size_t suffix = 0;
    while (suffix + prefix < old_clusters.size() &&
           suffix + prefix < new_clusters.size()) {
        const auto& old_cluster = old_clusters[old_clusters.size() - suffix - 1];
        const auto& new_cluster = new_clusters[new_clusters.size() - suffix - 1];
        if (old_value.substr(old_cluster.byte_offset, old_cluster.byte_length) !=
            new_value.substr(new_cluster.byte_offset, new_cluster.byte_length)) {
            break;
        }
        ++suffix;
    }
    return {{prefix, old_clusters.size() - suffix},
            {prefix, new_clusters.size() - suffix}};
}

std::string line_marker(DiffLineKind kind) {
    switch (kind) {
    case DiffLineKind::Added:
        return "+";
    case DiffLineKind::Removed:
        return "-";
    case DiffLineKind::Context:
        return " ";
    case DiffLineKind::Metadata:
        return "\\";
    case DiffLineKind::Fold:
        return "â¦";
    }
    return " ";
}

std::string class_for(DiffLineKind kind) {
    return to_string(kind);
}

} // namespace

const char* to_string(DiffViewMode mode) noexcept {
    switch (mode) {
    case DiffViewMode::Inline:
        return "inline";
    case DiffViewMode::SideBySide:
        return "side-by-side";
    }
    return "inline";
}

std::optional<DiffViewMode>
diff_view_mode_from_string(std::string_view value) noexcept {
    if (value == "inline") {
        return DiffViewMode::Inline;
    }
    if (value == "side-by-side") {
        return DiffViewMode::SideBySide;
    }
    return std::nullopt;
}

const char* to_string(DiffLineKind kind) noexcept {
    switch (kind) {
    case DiffLineKind::Context:
        return "context";
    case DiffLineKind::Added:
        return "added";
    case DiffLineKind::Removed:
        return "removed";
    case DiffLineKind::Metadata:
        return "metadata";
    case DiffLineKind::Fold:
        return "fold";
    }
    return "context";
}

AgentDiffModel::AgentDiffModel(AgentDiffViewConfig config) : config_(config) {
    if (config_.max_hunks < 1 || config_.max_hunks > kMaximumHunks ||
        config_.max_lines < 1 || config_.max_lines > kMaximumLines ||
        config_.max_line_bytes < kTruncatedMarker.size() ||
        config_.max_line_bytes > kMaximumLineBytes ||
        config_.max_total_bytes < config_.max_line_bytes ||
        config_.max_total_bytes > kMaximumBytes ||
        config_.projection_hunks < 1 ||
        config_.projection_hunks > kMaximumProjectionHunks ||
        config_.max_projection_lines < 1 ||
        config_.max_projection_lines > kMaximumProjectionLines ||
        config_.context_lines > kMaximumContextLines) {
        throw std::invalid_argument(
            "agent-diff-view bounds require hunks [1,100000], lines "
            "[1,1000000], line bytes [20,4194304], line bytes <= total <= "
            "268435456, projected hunks [1,25], projected lines [1,50000], "
            "and context lines [0,1000]");
    }
}

const DiffHunk* AgentDiffModel::hunk(std::size_t index) const noexcept {
    return index < hunks_.size() ? &hunks_[index] : nullptr;
}

std::optional<AgentDiffModel::ParsedHeader>
AgentDiffModel::parse_hunk_header(std::string_view line) {
    if (line.rfind("@@ -", 0) != 0) {
        return std::nullopt;
    }
    std::size_t cursor = 4;
    ParsedHeader selected;
    if (!parse_unsigned(line, cursor, selected.old_start)) {
        return std::nullopt;
    }
    selected.old_count = 1;
    if (cursor < line.size() && line[cursor] == ',') {
        ++cursor;
        if (!parse_unsigned(line, cursor, selected.old_count)) {
            return std::nullopt;
        }
    }
    if (cursor + 2 > line.size() || line[cursor] != ' ' ||
        line[cursor + 1] != '+') {
        return std::nullopt;
    }
    cursor += 2;
    if (!parse_unsigned(line, cursor, selected.new_start)) {
        return std::nullopt;
    }
    selected.new_count = 1;
    if (cursor < line.size() && line[cursor] == ',') {
        ++cursor;
        if (!parse_unsigned(line, cursor, selected.new_count)) {
            return std::nullopt;
        }
    }
    if (cursor + 3 > line.size() || line.substr(cursor, 3) != " @@") {
        return std::nullopt;
    }
    return selected;
}

std::pair<std::string, bool>
AgentDiffModel::bounded_line(std::string_view value) const {
    const std::string safe = text::sanitize(value);
    if (safe.size() <= config_.max_line_bytes) {
        return {safe, false};
    }
    const std::size_t marker_size = kTruncatedMarker.size();
    const std::size_t maximum = config_.max_line_bytes > marker_size
                                    ? config_.max_line_bytes - marker_size
                                    : 0;
    std::string selected = grapheme_prefix(safe, maximum);
    while (selected.size() > maximum) {
        const auto clusters = text::grapheme_clusters(selected);
        if (clusters.empty()) {
            selected.clear();
            break;
        }
        selected.resize(clusters.back().byte_offset);
    }
    if (config_.max_line_bytes >= marker_size) {
        selected += kTruncatedMarker;
    } else {
        selected = grapheme_prefix(kTruncatedMarker, config_.max_line_bytes);
    }
    return {std::move(selected), true};
}

bool AgentDiffModel::can_retain(std::size_t bytes) const noexcept {
    return retained_lines_ < config_.max_lines &&
           bytes <= config_.max_total_bytes - retained_bytes_;
}

void AgentDiffModel::compute_changed_spans(DiffHunk& hunk) {
    std::size_t cursor = 0;
    while (cursor < hunk.lines.size()) {
        if (hunk.lines[cursor].kind != DiffLineKind::Removed) {
            ++cursor;
            continue;
        }
        const std::size_t removed_begin = cursor;
        while (cursor < hunk.lines.size() &&
               hunk.lines[cursor].kind == DiffLineKind::Removed) {
            ++cursor;
        }
        const std::size_t added_begin = cursor;
        while (cursor < hunk.lines.size() &&
               hunk.lines[cursor].kind == DiffLineKind::Added) {
            ++cursor;
        }
        const std::size_t pairs = std::min(cursor - added_begin,
                                           added_begin - removed_begin);
        for (std::size_t i = 0; i < pairs; ++i) {
            auto spans = changed_pair(hunk.lines[removed_begin + i].text,
                                      hunk.lines[added_begin + i].text);
            if (spans.first.start < spans.first.end) {
                hunk.lines[removed_begin + i].changed_span = spans.first;
            }
            if (spans.second.start < spans.second.end) {
                hunk.lines[added_begin + i].changed_span = spans.second;
            }
        }
    }
}

bool AgentDiffModel::load_unified(std::string_view source, std::string diff_id,
                                  std::string trace_id, std::string* error) {
    diff_id = text::sanitize(diff_id);
    trace_id = text::sanitize(trace_id);
    if (diff_id.empty() || trace_id.empty() ||
        diff_id.size() > kMaximumIdentityBytes ||
        trace_id.size() > kMaximumIdentityBytes ||
        diff_id.find('\n') != std::string::npos ||
        trace_id.find('\n') != std::string::npos) {
        if (error != nullptr) {
            *error = "agent-diff-view requires one-line diff and trace IDs "
                     "of at most 4096 bytes";
        }
        return false;
    }

    hunks_.clear();
    retained_lines_ = 0;
    retained_bytes_ = 0;
    total_hunks_ = 0;
    dropped_hunks_ = 0;
    dropped_lines_ = 0;
    truncated_lines_ = 0;
    truncated_ = false;
    next_hunk_id_ = 1;
    diff_id_ = std::move(diff_id);
    trace_id_ = std::move(trace_id);

    std::string old_path;
    std::string new_path;
    DiffHunk* current = nullptr;
    std::uint64_t old_line = 0;
    std::uint64_t new_line = 0;
    std::uint64_t old_remaining = 0;
    std::uint64_t new_remaining = 0;
    bool saw_hunk = false;

    std::size_t offset = 0;
    while (offset <= source.size()) {
        const std::size_t newline = source.find('\n', offset);
        const std::size_t end = newline == std::string_view::npos
                                    ? source.size()
                                    : newline;
        const std::string_view line = strip_cr(source.substr(offset, end - offset));
        offset = newline == std::string_view::npos ? source.size() + 1
                                                   : newline + 1;

        if (current != nullptr && old_remaining == 0 && new_remaining == 0 &&
            line.rfind("\\ No newline", 0) != 0) {
            current = nullptr;
        }
        if (current == nullptr && line.rfind("--- ", 0) == 0) {
            auto [selected, was_truncated] =
                bounded_line(path_from_header(line));
            old_path = std::move(selected);
            if (was_truncated) {
                ++truncated_lines_;
                truncated_ = true;
            }
            continue;
        }
        if (current == nullptr && line.rfind("+++ ", 0) == 0) {
            auto [selected, was_truncated] =
                bounded_line(path_from_header(line));
            new_path = std::move(selected);
            if (was_truncated) {
                ++truncated_lines_;
                truncated_ = true;
            }
            continue;
        }
        if (const auto parsed = parse_hunk_header(line)) {
            saw_hunk = true;
            ++total_hunks_;
            old_line = parsed->old_start;
            new_line = parsed->new_start;
            old_remaining = parsed->old_count;
            new_remaining = parsed->new_count;
            const auto [header, header_truncated] = bounded_line(line);
            const std::size_t hunk_bytes =
                header.size() + old_path.size() + new_path.size();
            if (hunks_.size() >= config_.max_hunks ||
                !can_retain(hunk_bytes)) {
                ++dropped_hunks_;
                truncated_ = true;
                current = nullptr;
                continue;
            }
            DiffHunk hunk;
            hunk.id = next_hunk_id_++;
            hunk.old_path = old_path;
            hunk.new_path = new_path;
            hunk.header = header;
            hunk.old_start = parsed->old_start;
            hunk.old_count = parsed->old_count;
            hunk.new_start = parsed->new_start;
            hunk.new_count = parsed->new_count;
            hunks_.push_back(std::move(hunk));
            current = &hunks_.back();
            retained_bytes_ += hunk_bytes;
            if (header_truncated) {
                ++truncated_lines_;
                truncated_ = true;
            }
            continue;
        }
        if (current == nullptr) {
            if (saw_hunk && !line.empty() && line[0] != '\\') {
                ++dropped_lines_;
                truncated_ = true;
            }
            continue;
        }

        DiffLine selected;
        if (!line.empty() && line[0] == '+') {
            selected.kind = DiffLineKind::Added;
            selected.new_line = new_line++;
            if (new_remaining > 0)
                --new_remaining;
            selected.text = std::string(line.substr(1));
        } else if (!line.empty() && line[0] == '-') {
            selected.kind = DiffLineKind::Removed;
            selected.old_line = old_line++;
            if (old_remaining > 0)
                --old_remaining;
            selected.text = std::string(line.substr(1));
        } else if (!line.empty() && line[0] == ' ') {
            selected.kind = DiffLineKind::Context;
            selected.old_line = old_line++;
            selected.new_line = new_line++;
            if (old_remaining > 0)
                --old_remaining;
            if (new_remaining > 0)
                --new_remaining;
            selected.text = std::string(line.substr(1));
        } else if (line.rfind("\\ No newline", 0) == 0) {
            selected.kind = DiffLineKind::Metadata;
            selected.text = std::string(line.substr(1));
        } else {
            // A non-diff metadata line ends this retained hunk's body.
            current = nullptr;
            continue;
        }

        auto [bounded, was_truncated] = bounded_line(selected.text);
        selected.text = std::move(bounded);
        selected.truncated = was_truncated;
        if (!can_retain(selected.text.size())) {
            ++dropped_lines_;
            truncated_ = true;
            continue;
        }
        retained_bytes_ += selected.text.size();
        ++retained_lines_;
        if (was_truncated) {
            ++truncated_lines_;
            truncated_ = true;
        }
        current->lines.push_back(std::move(selected));
    }

    for (DiffHunk& hunk : hunks_) {
        compute_changed_spans(hunk);
    }
    changed();
    return true;
}

void AgentDiffModel::clear() {
    hunks_.clear();
    retained_lines_ = 0;
    retained_bytes_ = 0;
    total_hunks_ = 0;
    dropped_hunks_ = 0;
    dropped_lines_ = 0;
    truncated_lines_ = 0;
    truncated_ = false;
    diff_id_.clear();
    trace_id_.clear();
    changed();
}

std::string AgentDiffModel::export_unified() const {
    std::ostringstream out;
    std::string previous_old;
    std::string previous_new;
    for (const DiffHunk& hunk : hunks_) {
        if (hunk.old_path != previous_old || hunk.new_path != previous_new) {
            out << "--- " << hunk.old_path << '\n'
                << "+++ " << hunk.new_path << '\n';
            previous_old = hunk.old_path;
            previous_new = hunk.new_path;
        }
        out << hunk.header << '\n';
        for (const DiffLine& line : hunk.lines) {
            out << line_marker(line.kind) << line.text << '\n';
        }
    }
    return out.str();
}

std::uint64_t AgentDiffModel::add_observer(Observer observer) {
    observers_.emplace_back(next_observer_id_, std::move(observer));
    return next_observer_id_++;
}

bool AgentDiffModel::remove_observer(std::uint64_t id) {
    const auto found = std::find_if(observers_.begin(), observers_.end(),
                                    [id](const auto& pair) {
                                        return pair.first == id;
                                    });
    if (found == observers_.end()) {
        return false;
    }
    observers_.erase(found);
    return true;
}

void AgentDiffModel::changed() {
    ++revision_;
    const auto snapshot = observers_;
    for (const auto& [_, observer] : snapshot) {
        if (observer) {
            observer();
        }
    }
}

nlohmann::json AgentDiffModel::inspect() const {
    nlohmann::json hunk_rows = nlohmann::json::array();
    for (const DiffHunk& selected : hunks_) {
        hunk_rows.push_back({
            {"id", selected.id},
            {"old_path", selected.old_path},
            {"new_path", selected.new_path},
            {"header", selected.header},
            {"old_start", selected.old_start},
            {"old_count", selected.old_count},
            {"new_start", selected.new_start},
            {"new_count", selected.new_count},
            {"retained_lines", selected.lines.size()},
        });
    }
    return {
        {"diff_id", diff_id_},
        {"trace_id", trace_id_},
        {"revision", revision_},
        {"total_hunks", total_hunks_},
        {"retained_hunks", hunks_.size()},
        {"retained_lines", retained_lines_},
        {"retained_bytes", retained_bytes_},
        {"dropped_hunks", dropped_hunks_},
        {"dropped_lines", dropped_lines_},
        {"truncated_lines", truncated_lines_},
        {"truncated", truncated_},
        {"hunks", std::move(hunk_rows)},
    };
}

WidgetConfig AgentDiffView::diff_config(WidgetConfig config) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        config.type_name = "AgentDiffView";
    }
    if (config.style_role.empty()) {
        config.style_role = "agent-diff-view";
    }
    config.focusable = true;
    return config;
}

AgentDiffView::AgentDiffView(WidgetConfig config,
                             AgentDiffViewConfig model_config)
    : AgentDiffView(std::move(config),
                    std::make_shared<AgentDiffModel>(model_config)) {}

AgentDiffView::AgentDiffView(WidgetConfig config,
                             std::shared_ptr<AgentDiffModel> owned_model)
    : AgentDiffView(std::move(config), owned_model, *owned_model) {}

AgentDiffView::AgentDiffView(WidgetConfig config, AgentDiffModel& model)
    : AgentDiffView(std::move(config), nullptr, model) {}

AgentDiffView::AgentDiffView(WidgetConfig config,
                             std::shared_ptr<AgentDiffModel> owned_model,
                             AgentDiffModel& model)
    : DataWidget(diff_config(std::move(config))),
      owned_model_(std::move(owned_model)), model_(model),
      inline_buffer_(std::make_shared<TextBuffer>(TextBuffer::Config{
          model.config().max_projection_lines,
          model.config().max_line_bytes + 128})),
      old_buffer_(std::make_shared<TextBuffer>(TextBuffer::Config{
          model.config().max_projection_lines,
          model.config().max_line_bytes + 128})),
      new_buffer_(std::make_shared<TextBuffer>(TextBuffer::Config{
          model.config().max_projection_lines,
          model.config().max_line_bytes + 128})),
      mode_(&properties(), "mode", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.initial = "inline";
          declaration.invalidation = InvalidationClass::Measure;
          declaration.config_eligible = true;
          declaration.normalize = [](const std::string& value) {
              if (!diff_view_mode_from_string(value).has_value()) {
                  throw PropertyError(
                      "agent-diff-view.mode: expected inline or side-by-side");
              }
              return value;
          };
          return declaration;
      }()) {
    auto inline_view = std::make_unique<DiffPane>(
        child_config(std::string(id()) + ".inline", "agent-diff-inline"),
        inline_buffer_);
    inline_ = inline_view.get();
    inline_->set_wrap(TextWrap::None);
    inline_->set_selectable(true);
    add_child(std::move(inline_view));

    auto old_view = std::make_unique<DiffPane>(
        child_config(std::string(id()) + ".old", "agent-diff-old"),
        old_buffer_);
    old_ = old_view.get();
    old_->set_wrap(TextWrap::None);
    old_->set_selectable(true);
    old_->set_visibility(Visibility::HIDDEN);
    add_child(std::move(old_view));

    auto new_view = std::make_unique<DiffPane>(
        child_config(std::string(id()) + ".new", "agent-diff-new"),
        new_buffer_);
    new_ = new_view.get();
    new_->set_wrap(TextWrap::None);
    new_->set_selectable(true);
    new_->set_visibility(Visibility::HIDDEN);
    add_child(std::move(new_view));

    mode_.add_observer([this](const std::string&, const std::string&) {
        rebuild_projection();
        mark_invalidated(InvalidationClass::Measure);
    });
    model_observer_ = model_.add_observer([this] {
        if (current_hunk_ >= model_.retained_hunks()) {
            current_hunk_ = model_.retained_hunks() == 0
                                ? 0
                                : model_.retained_hunks() - 1;
        }
        rebuild_projection();
    });
    rebuild_projection();
}

AgentDiffView::~AgentDiffView() {
    *alive_ = 1;
    detach_services();
    model_.remove_observer(model_observer_);
    // Children subscribe to the owned model; destroy them before the
    // members (owned_model_) die — see AgentGraph's destructor note.
    destroy_children();
}

DiffViewMode AgentDiffView::mode() const noexcept {
    return *diff_view_mode_from_string(mode_.get());
}

void AgentDiffView::set_mode(DiffViewMode selected) {
    mode_.set(to_string(selected));
}

bool AgentDiffView::select_hunk(std::size_t index) {
    if (index >= model_.retained_hunks() || index == current_hunk_) {
        return false;
    }
    current_hunk_ = index;
    rebuild_projection();
    mark_invalidated(InvalidationClass::Semantics);
    return true;
}

bool AgentDiffView::next_hunk() {
    return current_hunk_ + 1 < model_.retained_hunks() &&
           select_hunk(current_hunk_ + 1);
}

bool AgentDiffView::previous_hunk() {
    return current_hunk_ > 0 && select_hunk(current_hunk_ - 1);
}

bool AgentDiffView::scroll_rows(std::int64_t delta) {
    if (mode() == DiffViewMode::Inline) {
        return inline_->scroll_rows(delta);
    }
    const bool old_moved = old_->scroll_rows(delta);
    const bool new_moved = new_->scroll_rows(delta);
    return old_moved || new_moved;
}

bool AgentDiffView::scroll_pages(std::int64_t pages) {
    if (mode() == DiffViewMode::Inline) {
        return inline_->scroll_pages(pages);
    }
    const bool old_moved = old_->scroll_pages(pages);
    const bool new_moved = new_->scroll_pages(pages);
    return old_moved || new_moved;
}

std::vector<DiffLine> AgentDiffView::folded_lines(const DiffHunk& hunk,
                                                  std::size_t context_lines,
                                                  std::size_t max_output) {
    std::vector<DiffLine> result;
    result.reserve(std::min(max_output, hunk.lines.size()));
    std::size_t cursor = 0;
    while (cursor < hunk.lines.size() && result.size() < max_output) {
        if (hunk.lines[cursor].kind != DiffLineKind::Context) {
            result.push_back(hunk.lines[cursor++]);
            continue;
        }
        const std::size_t begin = cursor;
        while (cursor < hunk.lines.size() &&
               hunk.lines[cursor].kind == DiffLineKind::Context) {
            ++cursor;
        }
        const std::size_t count = cursor - begin;
        if (count <= context_lines * 2 + 1) {
            const std::size_t retained =
                std::min(count, max_output - result.size());
            result.insert(result.end(), hunk.lines.begin() + begin,
                          hunk.lines.begin() + begin + retained);
            continue;
        }
        const std::size_t leading =
            std::min(context_lines, max_output - result.size());
        result.insert(result.end(), hunk.lines.begin() + begin,
                      hunk.lines.begin() + begin + leading);
        if (result.size() == max_output)
            break;
        DiffLine fold;
        fold.kind = DiffLineKind::Fold;
        fold.text = std::to_string(count - context_lines * 2) +
                    " unchanged lines folded";
        result.push_back(std::move(fold));
        const std::size_t trailing =
            std::min(context_lines, max_output - result.size());
        result.insert(result.end(), hunk.lines.begin() + cursor - trailing,
                      hunk.lines.begin() + cursor);
    }
    return result;
}

std::string AgentDiffView::numbered(std::optional<std::uint64_t> number,
                                    std::string_view value) {
    std::string prefix = number.has_value() ? std::to_string(*number) : "";
    if (prefix.size() < 6) {
        prefix.insert(prefix.begin(), 6 - prefix.size(), ' ');
    }
    return prefix + " │ " + std::string(value);
}

std::size_t AgentDiffView::prefix_graphemes(std::string_view prefix) {
    return text::grapheme_count(prefix);
}

void AgentDiffView::assign_projection(
    TextView& view, const std::vector<ProjectedLine>& rows) {
    std::ostringstream text;
    for (std::size_t i = 0; i < rows.size(); ++i) {
        if (i != 0) {
            text << '\n';
        }
        text << rows[i].text;
    }
    view.set_text(text.str());
    std::vector<TextLineDecoration> decorations;
    decorations.reserve(rows.size());
    for (std::size_t i = 0; i < rows.size() && i < view.buffer().size(); ++i) {
        decorations.push_back(TextLineDecoration{
            view.buffer().line(i).id, rows[i].line_class, rows[i].spans});
    }
    std::string error;
    if (!view.set_line_decorations(std::move(decorations), &error)) {
        throw std::logic_error("agent-diff-view projection decoration: " +
                               error);
    }
}

void AgentDiffView::project_inline(
    const std::vector<const DiffHunk*>& hunks) {
    std::vector<ProjectedLine> rows;
    rows.reserve(std::min(model_.config().max_projection_lines,
                          model_.retained_lines() + hunks.size() * 3));
    const auto push = [this, &rows](ProjectedLine row) {
        if (rows.size() < model_.config().max_projection_lines) {
            rows.push_back(std::move(row));
            return true;
        }
        return false;
    };
    push({"hunk " + std::to_string(current_hunk_ + 1) + "/" +
              std::to_string(model_.total_hunks()),
          "position", {}});
    for (const DiffHunk* hunk : hunks) {
        if (!push({hunk->old_path + " â " + hunk->new_path, "file", {}}) ||
            !push({hunk->header, hunk->id == model_.hunk(current_hunk_)->id
                                     ? "hunk-current"
                                     : "hunk",
                   {}})) {
            break;
        }
        for (const DiffLine& line : folded_lines(
                 *hunk, model_.config().context_lines,
                 model_.config().max_projection_lines - rows.size())) {
            const std::string old_prefix =
                numbered(line.old_line, line_marker(line.kind));
            std::string value = old_prefix + " " + line.text;
            std::vector<TextDecorationSpan> spans;
            if (line.changed_span.has_value()) {
                const std::size_t offset = prefix_graphemes(old_prefix + " ");
                spans.push_back({offset + line.changed_span->start,
                                 offset + line.changed_span->end, "changed"});
            }
            if (!push({std::move(value), class_for(line.kind),
                       std::move(spans)})) {
                break;
            }
        }
        if (rows.size() >= model_.config().max_projection_lines) {
            break;
        }
    }
    if (rows.size() == model_.config().max_projection_lines && !rows.empty()) {
        rows.back() = {"â¦ projection clipped", "truncated", {}};
    }
    materialized_rows_ = rows.size();
    assign_projection(*inline_, rows);
}

void AgentDiffView::project_side_by_side(
    const std::vector<const DiffHunk*>& hunks) {
    std::vector<ProjectedLine> old_rows;
    std::vector<ProjectedLine> new_rows;
    const auto push = [this, &old_rows, &new_rows](ProjectedLine old_row,
                                                   ProjectedLine new_row) {
        if (old_rows.size() >= model_.config().max_projection_lines) {
            return false;
        }
        old_rows.push_back(std::move(old_row));
        new_rows.push_back(std::move(new_row));
        return true;
    };
    const std::string position = "hunk " + std::to_string(current_hunk_ + 1) +
                                 "/" + std::to_string(model_.total_hunks());
    push({position, "position", {}}, {position, "position", {}});
    for (const DiffHunk* hunk : hunks) {
        const std::string hunk_class =
            hunk->id == model_.hunk(current_hunk_)->id ? "hunk-current" : "hunk";
        if (!push({hunk->old_path, "file", {}},
                  {hunk->new_path, "file", {}}) ||
            !push({hunk->header, hunk_class, {}},
                  {hunk->header, hunk_class, {}})) {
            break;
        }
        const std::vector<DiffLine> lines =
            folded_lines(*hunk, model_.config().context_lines,
                         model_.config().max_projection_lines - old_rows.size());
        std::size_t cursor = 0;
        while (cursor < lines.size()) {
            if (lines[cursor].kind != DiffLineKind::Removed) {
                const DiffLine& line = lines[cursor++];
                const std::string old_text =
                    numbered(line.old_line,
                             line.kind == DiffLineKind::Added ? "" : line.text);
                const std::string new_text =
                    numbered(line.new_line,
                             line.kind == DiffLineKind::Removed ? "" : line.text);
                const std::string old_class = line.kind == DiffLineKind::Added
                                                  ? "empty"
                                                  : class_for(line.kind);
                const std::string new_class = line.kind == DiffLineKind::Removed
                                                  ? "empty"
                                                  : class_for(line.kind);
                if (!push({old_text, old_class, {}},
                          {new_text, new_class, {}})) {
                    break;
                }
                continue;
            }
            const std::size_t removed_begin = cursor;
            while (cursor < lines.size() &&
                   lines[cursor].kind == DiffLineKind::Removed) {
                ++cursor;
            }
            const std::size_t added_begin = cursor;
            while (cursor < lines.size() &&
                   lines[cursor].kind == DiffLineKind::Added) {
                ++cursor;
            }
            const std::size_t count = std::max(added_begin - removed_begin,
                                               cursor - added_begin);
            for (std::size_t i = 0; i < count; ++i) {
                const DiffLine* removed =
                    removed_begin + i < added_begin ? &lines[removed_begin + i]
                                                    : nullptr;
                const DiffLine* added = added_begin + i < cursor
                                            ? &lines[added_begin + i]
                                            : nullptr;
                const std::string old_prefix = numbered(
                    removed ? removed->old_line : std::nullopt, "");
                const std::string new_prefix = numbered(
                    added ? added->new_line : std::nullopt, "");
                std::vector<TextDecorationSpan> old_spans;
                std::vector<TextDecorationSpan> new_spans;
                if (removed && removed->changed_span) {
                    const std::size_t offset = prefix_graphemes(old_prefix);
                    old_spans.push_back(
                        {offset + removed->changed_span->start,
                         offset + removed->changed_span->end, "changed"});
                }
                if (added && added->changed_span) {
                    const std::size_t offset = prefix_graphemes(new_prefix);
                    new_spans.push_back({offset + added->changed_span->start,
                                         offset + added->changed_span->end,
                                         "changed"});
                }
                if (!push({old_prefix + (removed ? removed->text : ""),
                           removed ? "removed" : "empty", std::move(old_spans)},
                          {new_prefix + (added ? added->text : ""),
                           added ? "added" : "empty", std::move(new_spans)})) {
                    break;
                }
            }
        }
        if (old_rows.size() >= model_.config().max_projection_lines) {
            break;
        }
    }
    if (old_rows.size() == model_.config().max_projection_lines &&
        !old_rows.empty()) {
        old_rows.back() = {"â¦ projection clipped", "truncated", {}};
        new_rows.back() = {"â¦ projection clipped", "truncated", {}};
    }
    materialized_rows_ = old_rows.size();
    assign_projection(*old_, old_rows);
    assign_projection(*new_, new_rows);
}

void AgentDiffView::rebuild_projection() {
    const bool empty = model_.retained_hunks() == 0;
    if (empty) {
        materialized_hunks_ = 0;
        materialized_rows_ = 0;
        assign_projection(*inline_, {{"No diff hunks", "empty", {}}});
        assign_projection(*old_, {{"No diff hunks", "empty", {}}});
        assign_projection(*new_, {{"No diff hunks", "empty", {}}});
        set_presentation_state(PresentationState::Empty,
                               PresentationStateMachine::Context{"No diff hunks"});
    } else {
        if (presentation_state() == PresentationState::Empty) {
            set_presentation_state(PresentationState::Normal);
        }
        const std::size_t wanted = std::min(model_.config().projection_hunks,
                                            model_.retained_hunks());
        std::size_t begin = current_hunk_ > wanted / 2
                                ? current_hunk_ - wanted / 2
                                : 0;
        if (begin + wanted > model_.retained_hunks()) {
            begin = model_.retained_hunks() - wanted;
        }
        std::vector<const DiffHunk*> selected;
        selected.reserve(wanted);
        for (std::size_t i = begin; i < begin + wanted; ++i) {
            selected.push_back(model_.hunk(i));
        }
        materialized_hunks_ = selected.size();
        if (mode() == DiffViewMode::Inline) {
            project_inline(selected);
        } else {
            project_side_by_side(selected);
        }
    }
    const bool inline_mode = mode() == DiffViewMode::Inline;
    inline_->set_visibility(inline_mode ? Visibility::VISIBLE
                                        : Visibility::HIDDEN);
    old_->set_visibility(inline_mode ? Visibility::HIDDEN
                                     : Visibility::VISIBLE);
    new_->set_visibility(inline_mode ? Visibility::HIDDEN
                                     : Visibility::VISIBLE);
    mark_invalidated(InvalidationClass::Measure);
}

DiffReviewRequest AgentDiffView::request() const {
    return {model_.diff_id(), model_.trace_id(), model_.export_unified(),
            model_.total_hunks()};
}

commands::CommandResult
AgentDiffView::act(bool apply, const commands::CommandContext& context) {
    if (actions_ == nullptr || model_.retained_hunks() == 0) {
        return commands::CommandResult::failed(
            "agent-diff-view: diff or host approval action service unavailable");
    }
    if (apply && model_.truncated()) {
        return commands::CommandResult::failed(
            "agent-diff-view: truncated diffs cannot be applied");
    }
    const DiffReviewRequest selected = request();
    const bool enabled = apply ? actions_->can_apply(selected, context)
                               : actions_->can_reject(selected, context);
    if (!enabled) {
        return commands::CommandResult::failed(
            "agent-diff-view: capability or approval unavailable");
    }
    return apply ? actions_->request_apply_approval(selected, context)
                 : actions_->request_reject_approval(selected, context);
}

void AgentDiffView::register_commands() {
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
    ensure("diff.hunk.next", "Select next diff hunk");
    ensure("diff.hunk.previous", "Select previous diff hunk");
    ensure("diff.mode.toggle", "Toggle diff layout mode");
    ensure("diff.scroll.line", "Scroll diff by lines",
           {{"delta", commands::ArgKind::Integer, false, false}});
    ensure("diff.scroll.page", "Scroll diff by pages",
           {{"pages", commands::ArgKind::Integer, false, false}});
    ensure("diff.apply", "Apply diff through approval");
    ensure("diff.reject", "Reject diff through approval");

    const std::weak_ptr<int> guard = alive_;
    const auto add = [this, guard](std::string id,
                                   commands::CommandHandler handler,
                                   commands::EnabledPredicate enabled = nullptr) {
        command_handlers_.push_back(commands_->add_handler(
            std::move(id), commands::HandlerTier::WidgetLocal,
            std::string(this->id()),
            [guard, enabled = std::move(enabled)](
                const commands::CommandContext& context) {
                return !guard.expired() && (!enabled || enabled(context));
            },
            [guard, handler = std::move(handler)](
                const commands::CommandContext& context) {
                return guard.expired()
                           ? commands::CommandResult::failed(
                                 "agent diff view destroyed")
                           : handler(context);
            }));
    };
    add("diff.hunk.next", [this](const auto&) {
        return next_hunk() ? commands::CommandResult::completed()
                           : commands::CommandResult::failed("no next diff hunk");
    });
    add("diff.hunk.previous", [this](const auto&) {
        return previous_hunk()
                   ? commands::CommandResult::completed()
                   : commands::CommandResult::failed("no previous diff hunk");
    });
    add("diff.mode.toggle", [this](const auto&) {
        set_mode(mode() == DiffViewMode::Inline ? DiffViewMode::SideBySide
                                                : DiffViewMode::Inline);
        return commands::CommandResult::completed({{"mode", to_string(mode())}});
    });
    add("diff.scroll.line", [this](const auto& context) {
        const std::int64_t delta = context.args.value("delta", 1);
        return scroll_rows(delta)
                   ? commands::CommandResult::completed()
                   : commands::CommandResult::failed("diff cannot scroll further");
    });
    add("diff.scroll.page", [this](const auto& context) {
        const std::int64_t pages = context.args.value("pages", 1);
        return scroll_pages(pages)
                   ? commands::CommandResult::completed()
                   : commands::CommandResult::failed("diff cannot scroll further");
    });
    add("diff.apply", [this](const auto& context) { return act(true, context); },
        [this](const auto& context) {
            if (actions_ == nullptr || model_.retained_hunks() == 0 ||
                model_.truncated()) {
                return false;
            }
            return actions_->can_apply(request(), context);
        });
    add("diff.reject", [this](const auto& context) { return act(false, context); },
        [this](const auto& context) {
            if (actions_ == nullptr || model_.retained_hunks() == 0) {
                return false;
            }
            return actions_->can_reject(request(), context);
        });
}

std::vector<std::string> AgentDiffView::style_parts() const {
    return {"inline",      "old",          "new",      "position",
            "file",        "hunk",         "hunk-current",
            "context",     "added",        "removed",  "metadata",
            "fold",        "empty",        "truncated", "changed"};
}

nlohmann::json AgentDiffView::inspect() const {
    nlohmann::json out = DataWidget::inspect();
    out["model"] = model_.inspect();
    out["diff_view"] = {
        {"mode", to_string(mode())},
        {"current_hunk", model_.retained_hunks() == 0
                             ? nlohmann::json(nullptr)
                             : nlohmann::json(current_hunk_ + 1)},
        {"hunk_position", model_.retained_hunks() == 0
                              ? "hunk 0/0"
                              : "hunk " + std::to_string(current_hunk_ + 1) +
                                    "/" + std::to_string(model_.total_hunks())},
        {"materialized_hunks", materialized_hunks_},
        {"materialized_rows", materialized_rows_},
        {"projection_hunk_limit", model_.config().projection_hunks},
        {"projection_row_limit", model_.config().max_projection_lines},
        {"actions_available", actions_ != nullptr},
        {"filesystem_read_only", true},
    };
    out["accessibility"] = {
        {"role", "document"},
        {"label", "Diff review"},
        {"read_only", true},
        {"description", model_.retained_hunks() == 0
                            ? "No diff hunks"
                            : "hunk " + std::to_string(current_hunk_ + 1) +
                                  " of " + std::to_string(model_.total_hunks())},
    };
    return out;
}

Size AgentDiffView::on_measure(layout::LayoutContext&, Size available) {
    return available;
}

void AgentDiffView::on_arrange(layout::LayoutContext& context, Rect content) {
    if (mode() == DiffViewMode::Inline) {
        inline_->arrange(context, content);
        return;
    }
    const std::int32_t old_width = content.size.width / 2;
    old_->arrange(context,
                  Rect{content.origin, Size{old_width, content.size.height}});
    new_->arrange(
        context,
        Rect{Point{content.origin.x + old_width, content.origin.y},
             Size{content.size.width - old_width, content.size.height}});
}

void AgentDiffView::paint_children(Painter& painter) const {
    if (presentation_state() == PresentationState::Normal) {
        DataWidget::paint_children(painter);
    }
}

void AgentDiffView::on_mount() {
    if (tree() == nullptr) {
        return;
    }
    commands_ = tree()->command_registry();
    actions_ = tree()->diff_review_action_service();
    register_commands();
}

void AgentDiffView::on_unmount() {
    detach_services();
}

void AgentDiffView::detach_services() {
    if (commands_ != nullptr) {
        for (const std::uint64_t id : command_handlers_) {
            commands_->remove_handler(id);
        }
    }
    command_handlers_.clear();
    commands_ = nullptr;
    actions_ = nullptr;
}

} // namespace avui::widgets
