// TextView implementation — file 05 §6.2.4 (AVUI-WID-015).
#include <avui/widgets/text_view.hpp>

#include <algorithm>
#include <cctype>
#include <limits>
#include <numeric>
#include <set>
#include <utility>

#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/styled_sanitize.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaxSearchBytes = 1024;
constexpr std::size_t kMaxSearchScanBytes = 4 * kMaxSearchBytes;
constexpr std::size_t kMaxSearchMatches = 100000;
constexpr std::size_t kMaxHighlightRules = 64;
constexpr std::size_t kMaxStylePartBytes = 256;
constexpr std::size_t kMaxLineDecorations = 100000;
constexpr std::size_t kMaxDecorationSpansPerLine = 256;
constexpr std::uint64_t kMaxScrollSteps = 1000000;
constexpr std::int64_t kWheelRows = 3;
constexpr std::uint32_t kMaxScrollColumn = 1000000;

struct ScrollToRequest {
    std::optional<std::uint64_t> row;
    nlohmann::json anchor;
    std::uint32_t column = 0;
};

std::optional<std::uint64_t> bounded_unsigned(const nlohmann::json& value,
                                              std::uint64_t maximum) {
    if (value.is_number_unsigned()) {
        const std::uint64_t selected = value.get<std::uint64_t>();
        return selected <= maximum ? std::optional(selected) : std::nullopt;
    }
    if (value.is_number_integer()) {
        const std::int64_t selected = value.get<std::int64_t>();
        if (selected >= 0 && static_cast<std::uint64_t>(selected) <= maximum) {
            return static_cast<std::uint64_t>(selected);
        }
    }
    return std::nullopt;
}

std::optional<ScrollToRequest>
parse_scroll_to(const nlohmann::json& args, std::string& error) {
    const bool has_offset = args.contains("offset");
    const bool has_anchor = args.contains("anchor");
    if (has_offset == has_anchor) {
        error = "exactly one offset or anchor is required";
        return std::nullopt;
    }
    ScrollToRequest request;
    if (has_offset) {
        if (args.contains("column")) {
            error = "column belongs inside offset when offset is used";
            return std::nullopt;
        }
        const nlohmann::json& offset = args.at("offset");
        if (!offset.is_object() || !offset.contains("row") ||
            offset.size() > 2 ||
            (offset.size() == 2 && !offset.contains("column"))) {
            error = "offset must be {row, column?} with no other fields";
            return std::nullopt;
        }
        request.row = bounded_unsigned(
            offset.at("row"),
            static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max()));
        if (!request.row.has_value()) {
            error = "offset.row must be an integer in range 0..2^63-1";
            return std::nullopt;
        }
        if (offset.contains("column")) {
            const auto column =
                bounded_unsigned(offset.at("column"), kMaxScrollColumn);
            if (!column.has_value()) {
                error = "offset.column must be an integer in range 0..1000000";
                return std::nullopt;
            }
            request.column = static_cast<std::uint32_t>(*column);
        }
        return request;
    }
    if (args.at("anchor").is_null()) {
        error = "anchor must be a non-null exact JSON value";
        return std::nullopt;
    }
    request.anchor = args.at("anchor");
    if (args.contains("column")) {
        const auto column =
            bounded_unsigned(args.at("column"), kMaxScrollColumn);
        if (!column.has_value()) {
            error = "column must be an integer in range 0..1000000";
            return std::nullopt;
        }
        request.column = static_cast<std::uint32_t>(*column);
    }
    return request;
}

std::string ascii_fold(std::string_view value) {
    std::string out(value);
    for (char& c : out) {
        const auto byte = static_cast<unsigned char>(c);
        if (byte < 0x80) {
            c = static_cast<char>(std::tolower(byte));
        }
    }
    return out;
}

std::string_view bounded_utf8_prefix(std::string_view value,
                                     std::size_t maximum) {
    std::size_t end = std::min(value.size(), maximum);
    if (end < value.size()) {
        while (end > 0 &&
               (static_cast<unsigned char>(value[end]) & 0xc0u) == 0x80u) {
            --end;
        }
    }
    return value.substr(0, end);
}

std::size_t byte_at_grapheme(std::string_view value,
                             const std::vector<text::GraphemeCluster>& clusters,
                             std::size_t grapheme) {
    return grapheme >= clusters.size() ? value.size()
                                       : clusters[grapheme].byte_offset;
}

std::size_t grapheme_at_byte(const std::vector<text::GraphemeCluster>& clusters,
                             std::size_t byte) {
    return static_cast<std::size_t>(
        std::lower_bound(
            clusters.begin(), clusters.end(), byte,
            [](const text::GraphemeCluster& cluster, std::size_t offset) {
                return cluster.byte_offset < offset;
            }) -
        clusters.begin());
}

std::vector<std::pair<std::size_t, std::size_t>>
find_occurrences(std::string_view text_value, std::string_view needle_value,
                 bool case_sensitive, std::size_t limit) {
    std::vector<std::pair<std::size_t, std::size_t>> out;
    if (needle_value.empty() || limit == 0) {
        return out;
    }
    const std::string folded_text =
        case_sensitive ? std::string() : ascii_fold(text_value);
    const std::string folded_needle =
        case_sensitive ? std::string() : ascii_fold(needle_value);
    const std::string_view haystack =
        case_sensitive ? text_value : std::string_view(folded_text);
    const std::string_view needle =
        case_sensitive ? needle_value : std::string_view(folded_needle);
    std::size_t offset = 0;
    while (offset <= haystack.size() && out.size() < limit) {
        const std::size_t found = haystack.find(needle, offset);
        if (found == std::string_view::npos) {
            break;
        }
        out.emplace_back(found, found + needle.size());
        offset = found + std::max<std::size_t>(1, needle.size());
    }
    return out;
}

std::string command_error(std::string_view action, std::string_view detail) {
    return "text-view." + std::string(action) + ": " + std::string(detail);
}

} // namespace

WidgetConfig TextView::view_config(WidgetConfig config) {
    if (config.type_name == "Widget") {
        config.type_name = "TextView";
    }
    if (config.style_role.empty()) {
        config.style_role = "text-view";
    }
    config.focusable = true;
    return config;
}

TextView::TextView(WidgetConfig config)
    : TextView(std::move(config), std::make_shared<TextBuffer>()) {}

TextView::TextView(WidgetConfig config, std::shared_ptr<TextBuffer> buffer)
    : DataWidget(view_config(std::move(config))), buffer_(std::move(buffer)),
      wrap_(&properties(), "wrap",
            [] {
                PropertyDeclaration<std::string> declaration;
                declaration.initial = "word";
                declaration.invalidation = InvalidationClass::Measure;
                declaration.normalize = [](const std::string& value) {
                    TextWrap parsed;
                    if (!text_wrap_from_string(value, parsed)) {
                        throw PropertyError(
                            "text-view.wrap: expected none, char, or word");
                    }
                    return value;
                };
                declaration.config_eligible = true;
                return declaration;
            }()),
      align_(
          &properties(), "align",
          [] {
              PropertyDeclaration<std::string> declaration;
              declaration.initial = "left";
              declaration.invalidation = InvalidationClass::Paint;
              declaration.normalize = [](const std::string& value) {
                  TextAlign parsed;
                  if (!text_align_from_string(value, parsed)) {
                      throw PropertyError(
                          "text-view.align: expected left, center, or right");
                  }
                  return value;
              };
              declaration.config_eligible = true;
              return declaration;
          }()),
      follow_(&properties(), "follow",
              [] {
                  PropertyDeclaration<bool> declaration;
                  declaration.invalidation = InvalidationClass::Semantics;
                  declaration.config_eligible = true;
                  return declaration;
              }()),
      line_numbers_(&properties(), "line_numbers",
                    [] {
                        PropertyDeclaration<bool> declaration;
                        declaration.invalidation = InvalidationClass::Measure;
                        declaration.config_eligible = true;
                        return declaration;
                    }()),
      parse_ansi_(&properties(), "parse_ansi",
                  [] {
                      PropertyDeclaration<bool> declaration;
                      declaration.invalidation = InvalidationClass::Paint;
                      declaration.config_eligible = true;
                      return declaration;
                  }()),
      selectable_(&properties(), "selectable", [] {
          PropertyDeclaration<bool> declaration;
          declaration.initial = true;
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.config_eligible = true;
          return declaration;
      }()) {
    if (buffer_ == nullptr) {
        throw WidgetError("text-view.buffer: buffer must not be null");
    }
    top_line_id_ = buffer_->line(0).id;
    declare_interaction_dimension("following", {"paused", "following"},
                                  "paused");
    declare_interaction_dimension("selecting", {"idle", "selecting"}, "idle");
    declare_persistence_field(PersistenceField{
        "scroll_anchor",
        "object",
        {{"line_id", top_line_id_}, {"wrap_row", top_wrap_row_}},
        Sensitivity::Public,
        {}});
    declare_persistence_field(
        PersistenceField{"follow", "boolean", false, Sensitivity::Public, {}});

    wrap_.add_observer([this](const std::string&, const std::string& value) {
        text_wrap_from_string(value, wrap_value_);
        if (wrap_value_ != TextWrap::None) {
            horizontal_scroll_ = 0;
        }
        prepare_wrap_cache();
        const Anchor anchor = normalized_anchor({top_line_id_, top_wrap_row_});
        top_line_id_ = anchor.line_id;
        top_wrap_row_ = anchor.wrap_row;
    });
    align_.add_observer([this](const std::string&, const std::string& value) {
        text_align_from_string(value, align_value_);
    });
    follow_.add_observer([this](const bool& previous, const bool& value) {
        set_interaction("following", value ? "following" : "paused");
        if (value) {
            scroll_to_bottom();
        }
        if (mounted() && previous != value) {
            emit_event(
                value ? "view.follow_resumed" : "view.follow_paused",
                {{"line_id", top_line_id_}, {"wrap_row", top_wrap_row_}});
        }
    });
    line_numbers_.add_observer([this](const bool&, const bool&) {
        prepare_wrap_cache();
        if (following()) {
            scroll_to_bottom();
        }
    });
    selectable_.add_observer([this](const bool&, const bool& value) {
        if (!value) {
            clear_selection();
        }
    });
    buffer_observer_ = buffer_->add_observer(
        [this](const TextBufferChange& change) { note_buffer_change(change); });
}

TextView::~TextView() {
    detach_runtime_services();
    if (buffer_ != nullptr && buffer_observer_ != 0) {
        buffer_->remove_observer(buffer_observer_);
    }
}

void TextView::set_wrap(TextWrap value) { wrap_.set(to_string(value)); }

void TextView::set_align(TextAlign value) { align_.set(to_string(value)); }

bool TextView::valid_highlight_name(std::string_view name) {
    if (name.empty() || name.size() > kMaxStylePartBytes) {
        return false;
    }
    return std::all_of(name.begin(), name.end(), [](char value) {
        const auto byte = static_cast<unsigned char>(value);
        return (byte >= '0' && byte <= '9') ||
               (byte >= 'A' && byte <= 'Z') ||
               (byte >= 'a' && byte <= 'z') || value == '-' || value == '_';
    });
}

std::string TextView::one_line(std::string_view value) {
    std::string out =
        text::sanitize(bounded_utf8_prefix(value, kMaxSearchScanBytes));
    std::replace(out.begin(), out.end(), '\n', ' ');
    if (out.size() > kMaxSearchBytes) {
        const auto clusters = text::grapheme_clusters(out);
        std::size_t end = 0;
        for (const auto& cluster : clusters) {
            const std::size_t next = cluster.byte_offset + cluster.byte_length;
            if (next > kMaxSearchBytes) {
                break;
            }
            end = next;
        }
        out.resize(end);
    }
    return out;
}

bool TextView::set_highlights(std::vector<TextHighlightRule> rules,
                              std::string* error) {
    if (rules.size() > kMaxHighlightRules) {
        if (error != nullptr) {
            *error = "at most 64 highlight rules are allowed";
        }
        return false;
    }
    std::set<std::string> names;
    for (TextHighlightRule& rule : rules) {
        rule.needle = one_line(rule.needle);
        if (!valid_highlight_name(rule.name)) {
            if (error != nullptr) {
                *error = "highlight name must use identifier characters";
            }
            return false;
        }
        if (rule.needle.empty()) {
            if (error != nullptr) {
                *error = "highlight needle must not be empty";
            }
            return false;
        }
        if (!names.insert(rule.name).second) {
            if (error != nullptr) {
                *error = "highlight names must be unique";
            }
            return false;
        }
    }
    highlights_ = std::move(rules);
    mark_invalidated(InvalidationClass::Style);
    return true;
}

bool TextView::set_line_decorations(std::vector<TextLineDecoration> decorations,
                                    std::string* error) {
    if (decorations.size() > kMaxLineDecorations) {
        if (error != nullptr) {
            *error = "at most 100000 line decorations are allowed";
        }
        return false;
    }
    std::map<std::uint64_t, TextLineDecoration> selected;
    for (TextLineDecoration& decoration : decorations) {
        const std::optional<std::size_t> line_index =
            buffer_->find_line(decoration.line_id);
        if (!valid_highlight_name(decoration.line_class) ||
            !line_index.has_value()) {
            if (error != nullptr) {
                *error =
                    "line decoration requires a retained line and valid class";
            }
            return false;
        }
        if (decoration.spans.size() > kMaxDecorationSpansPerLine) {
            if (error != nullptr) {
                *error = "at most 256 decoration spans are allowed per line";
            }
            return false;
        }
        const std::size_t count =
            text::grapheme_count(buffer_->plain_line(*line_index));
        for (const TextDecorationSpan& span : decoration.spans) {
            if (!valid_highlight_name(span.style_part) ||
                span.grapheme_start >= span.grapheme_end ||
                span.grapheme_end > count) {
                if (error != nullptr) {
                    *error = "decoration span must be a valid in-line grapheme "
                             "range";
                }
                return false;
            }
        }
        if (!selected.emplace(decoration.line_id, std::move(decoration))
                 .second) {
            if (error != nullptr) {
                *error = "line decoration identities must be unique";
            }
            return false;
        }
    }
    line_decorations_ = std::move(selected);
    mark_invalidated(InvalidationClass::Style);
    return true;
}

void TextView::clear_line_decorations() {
    if (line_decorations_.empty()) {
        return;
    }
    line_decorations_.clear();
    mark_invalidated(InvalidationClass::Style);
}

bool TextView::add_line_decorations(
    const std::vector<TextLineDecoration>& decorations, std::string* error) {
    if (decorations.empty()) {
        return true;
    }
    for (const TextLineDecoration& decoration : decorations) {
        const std::optional<std::size_t> line_index =
            buffer_->find_line(decoration.line_id);
        if (!valid_highlight_name(decoration.line_class) ||
            !line_index.has_value()) {
            if (error != nullptr) {
                *error =
                    "line decoration requires a retained line and valid class";
            }
            return false;
        }
        if (decoration.spans.size() > kMaxDecorationSpansPerLine) {
            if (error != nullptr) {
                *error = "at most 256 decoration spans are allowed per line";
            }
            return false;
        }
        const std::size_t count =
            text::grapheme_count(buffer_->plain_line(*line_index));
        for (const TextDecorationSpan& span : decoration.spans) {
            if (!valid_highlight_name(span.style_part) ||
                span.grapheme_start >= span.grapheme_end ||
                span.grapheme_end > count) {
                if (error != nullptr) {
                    *error =
                        "decoration span must be a valid in-line grapheme "
                        "range";
                }
                return false;
            }
        }
    }
    std::size_t combined = line_decorations_.size();
    for (const TextLineDecoration& decoration : decorations) {
        if (line_decorations_.find(decoration.line_id) ==
            line_decorations_.end()) {
            ++combined;
        }
    }
    if (combined > kMaxLineDecorations) {
        if (error != nullptr) {
            *error = "at most 100000 line decorations are allowed";
        }
        return false;
    }
    for (const TextLineDecoration& decoration : decorations) {
        line_decorations_[decoration.line_id] = decoration;
    }
    mark_invalidated(InvalidationClass::Style);
    return true;
}

bool TextView::remove_line_decorations(
    const std::vector<std::uint64_t>& line_ids) {
    bool removed = false;
    for (const std::uint64_t line_id : line_ids) {
        const auto entry = line_decorations_.find(line_id);
        if (entry != line_decorations_.end()) {
            line_decorations_.erase(entry);
            removed = true;
        }
    }
    if (removed) {
        mark_invalidated(InvalidationClass::Style);
    }
    return removed;
}

std::optional<std::size_t> TextView::line_index(std::uint64_t line_id) const {
    for (std::size_t i = 0; i < buffer_->size(); ++i) {
        if (buffer_->line(i).id == line_id) {
            return i;
        }
    }
    return std::nullopt;
}

std::size_t TextView::gutter_width() const {
    if (!line_numbers_.get()) {
        return 0;
    }
    std::size_t digits = 1;
    for (std::size_t value = buffer_->size(); value >= 10; value /= 10) {
        ++digits;
    }
    return digits + 1;
}

std::size_t TextView::text_width() const {
    const std::int32_t width =
        content_rect().size.width - static_cast<std::int32_t>(gutter_width());
    return static_cast<std::size_t>(std::max<std::int32_t>(0, width));
}

void TextView::prepare_wrap_cache() const {
    wrap_cache_.set_layout(wrap_value_,
                           static_cast<std::int32_t>(text_width()));
}

TextView::Anchor TextView::normalized_anchor(Anchor anchor) const {
    prepare_wrap_cache();
    std::optional<std::size_t> index = line_index(anchor.line_id);
    if (!index.has_value()) {
        index = 0;
        anchor.line_id = buffer_->line(0).id;
        anchor.wrap_row = 0;
    }
    const TextLine& line = buffer_->line(*index);
    const auto& rows = wrap_cache_.rows(line, buffer_->plain_line(*index));
    anchor.wrap_row =
        rows.empty() ? 0 : std::min(anchor.wrap_row, rows.size() - 1);
    return anchor;
}

bool TextView::step_anchor(Anchor& anchor, int direction) const {
    anchor = normalized_anchor(anchor);
    const std::size_t index = *line_index(anchor.line_id);
    if (direction > 0) {
        const auto& rows =
            wrap_cache_.rows(buffer_->line(index), buffer_->plain_line(index));
        if (anchor.wrap_row + 1 < rows.size()) {
            ++anchor.wrap_row;
            return true;
        }
        if (index + 1 >= buffer_->size()) {
            return false;
        }
        anchor.line_id = buffer_->line(index + 1).id;
        anchor.wrap_row = 0;
        return true;
    }
    if (anchor.wrap_row > 0) {
        --anchor.wrap_row;
        return true;
    }
    if (index == 0) {
        return false;
    }
    anchor.line_id = buffer_->line(index - 1).id;
    const auto& rows = wrap_cache_.rows(buffer_->line(index - 1),
                                        buffer_->plain_line(index - 1));
    anchor.wrap_row = rows.empty() ? 0 : rows.size() - 1;
    return true;
}

bool TextView::scrollable_content() const {
    const std::size_t viewport = static_cast<std::size_t>(
        std::max<std::int32_t>(0, content_rect().size.height));
    prepare_wrap_cache();
    std::size_t rows = 0;
    const std::size_t width = text_width();
    for (std::size_t index = 0; index < buffer_->size(); ++index) {
        const std::string plain = buffer_->plain_line(index);
        const auto& wrapped = wrap_cache_.rows(buffer_->line(index), plain);
        rows += wrapped.size();
        if (rows > viewport ||
            (wrap_value_ == TextWrap::None && text::text_width(plain) > width)) {
            return true;
        }
    }
    return false;
}

std::vector<TextView::VisibleRow> TextView::visible_rows() const {
    std::vector<VisibleRow> out;
    const std::size_t height = static_cast<std::size_t>(
        std::max<std::int32_t>(0, content_rect().size.height));
    if (height == 0 || text_width() == 0) {
        return out;
    }
    Anchor anchor = normalized_anchor({top_line_id_, top_wrap_row_});
    while (out.size() < height) {
        const std::optional<std::size_t> index = line_index(anchor.line_id);
        if (!index.has_value()) {
            break;
        }
        const auto& rows = wrap_cache_.rows(buffer_->line(*index),
                                            buffer_->plain_line(*index));
        if (anchor.wrap_row < rows.size()) {
            out.push_back(
                VisibleRow{*index, anchor.wrap_row, rows[anchor.wrap_row]});
        }
        if (!step_anchor(anchor, 1)) {
            break;
        }
    }
    return out;
}

bool TextView::at_bottom() const {
    const std::vector<VisibleRow> rows = visible_rows();
    if (rows.empty()) {
        return true;
    }
    const VisibleRow& last = rows.back();
    if (last.line_index + 1 != buffer_->size()) {
        return false;
    }
    const auto& wrapped = wrap_cache_.rows(
        buffer_->line(last.line_index), buffer_->plain_line(last.line_index));
    return last.wrap_index + 1 >= wrapped.size();
}

void TextView::scroll_to_bottom() {
    prepare_wrap_cache();
    const std::size_t last = buffer_->size() - 1;
    const auto& rows =
        wrap_cache_.rows(buffer_->line(last), buffer_->plain_line(last));
    Anchor anchor{buffer_->line(last).id, rows.empty() ? 0 : rows.size() - 1};
    const std::int64_t height =
        std::max<std::int64_t>(1, content_rect().size.height);
    for (std::int64_t i = 1; i < height; ++i) {
        if (!step_anchor(anchor, -1)) {
            break;
        }
    }
    top_line_id_ = anchor.line_id;
    top_wrap_row_ = anchor.wrap_row;
}

nlohmann::json TextView::capture_persistence_field(std::string_view key) const {
    if (key == "scroll_anchor") {
        return {{"line_id", top_line_id_}, {"wrap_row", top_wrap_row_}};
    }
    return DataWidget::capture_persistence_field(key);
}

void TextView::restore_persistence_field(std::string_view key,
                                         const nlohmann::json& value) {
    if (key == "scroll_anchor") {
        if (!value.is_object() || !value.contains("line_id") ||
            !value.contains("wrap_row") ||
            !value["line_id"].is_number_integer() ||
            !value["wrap_row"].is_number_integer() ||
            value["line_id"].get<std::int64_t>() < 0 ||
            value["wrap_row"].get<std::int64_t>() < 0) {
            throw WidgetError("text-view.persistence: invalid scroll anchor");
        }
        const Anchor anchor =
            normalized_anchor({value["line_id"].get<std::uint64_t>(),
                               value["wrap_row"].get<std::size_t>()});
        top_line_id_ = anchor.line_id;
        top_wrap_row_ = anchor.wrap_row;
        mark_invalidated(InvalidationClass::Paint);
        return;
    }
    DataWidget::restore_persistence_field(key, value);
}

bool TextView::scroll_rows(std::int64_t delta, bool user) {
    Anchor anchor{top_line_id_, top_wrap_row_};
    bool moved = false;
    const int direction = delta < 0 ? -1 : 1;
    const std::uint64_t requested =
        delta == std::numeric_limits<std::int64_t>::min()
            ? static_cast<std::uint64_t>(
                  std::numeric_limits<std::int64_t>::max()) +
                  1u
            : static_cast<std::uint64_t>(delta < 0 ? -delta : delta);
    if (requested > kMaxScrollSteps) {
        return scroll_document(delta > 0, user);
    }
    for (std::uint64_t i = 0; i < requested; ++i) {
        if (!step_anchor(anchor, direction)) {
            break;
        }
        moved = true;
    }
    if (!moved) {
        if (user && delta > 0 && at_bottom()) {
            set_follow(true);
        }
        return false;
    }
    top_line_id_ = anchor.line_id;
    top_wrap_row_ = anchor.wrap_row;
    if (user && delta < 0) {
        set_follow(false);
    } else if (user && delta > 0 && at_bottom()) {
        set_follow(true);
    }
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

bool TextView::scroll_pages(std::int64_t pages, bool user) {
    const std::int64_t page =
        std::max<std::int64_t>(1, content_rect().size.height - 1);
    if (pages > 0 && pages > std::numeric_limits<std::int64_t>::max() / page) {
        return scroll_rows(std::numeric_limits<std::int64_t>::max(), user);
    }
    if (pages < 0 && pages < std::numeric_limits<std::int64_t>::min() / page) {
        return scroll_rows(std::numeric_limits<std::int64_t>::min(), user);
    }
    return scroll_rows(pages * page, user);
}

bool TextView::scroll_document(bool end, bool user) {
    const Anchor before{top_line_id_, top_wrap_row_};
    if (end) {
        scroll_to_bottom();
        if (user) {
            set_follow(true);
        }
    } else {
        top_line_id_ = buffer_->line(0).id;
        top_wrap_row_ = 0;
        if (user) {
            set_follow(false);
        }
    }
    const bool moved =
        before.line_id != top_line_id_ || before.wrap_row != top_wrap_row_;
    if (moved) {
        mark_invalidated(InvalidationClass::Paint);
    }
    return moved;
}

bool TextView::scroll_horizontal(std::int64_t cells) {
    if (wrap_value_ != TextWrap::None || cells == 0) {
        return false;
    }
    const std::uint32_t current = horizontal_scroll_;
    std::uint32_t next = current;
    if (cells > 0) {
        const std::uint64_t amount = static_cast<std::uint64_t>(cells);
        next = static_cast<std::uint32_t>(std::min<std::uint64_t>(
            std::numeric_limits<std::uint32_t>::max(),
            static_cast<std::uint64_t>(current) + amount));
    } else {
        const std::uint64_t amount =
            cells == std::numeric_limits<std::int64_t>::min()
                ? static_cast<std::uint64_t>(
                      std::numeric_limits<std::int64_t>::max()) +
                      1u
                : static_cast<std::uint64_t>(-cells);
        next = amount >= current ? 0
                                 : static_cast<std::uint32_t>(current - amount);
    }
    if (next == current) {
        return false;
    }
    horizontal_scroll_ = next;
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

void TextView::scroll_to_line(std::uint64_t line, std::uint32_t column) {
    const std::size_t selected = static_cast<std::size_t>(
        std::min<std::uint64_t>(
            line, static_cast<std::uint64_t>(buffer_->size() - 1)));
    top_line_id_ = buffer_->line(selected).id;
    top_wrap_row_ = 0;
    scroll_horizontal(static_cast<std::int64_t>(column) - horizontal_scroll_);
    if (wrap_value_ != TextWrap::None) {
        horizontal_scroll_ = 0;
    }
    if (follow_.get()) {
        set_follow(false);
    }
    mark_invalidated(InvalidationClass::Paint);
}

bool TextView::scroll_to_anchor(const nlohmann::json& anchor,
                                std::uint32_t column) {
    if (!anchor.is_object() || anchor.size() != 2 ||
        !anchor.contains("lineId") || !anchor.contains("wrapRow") ||
        (!anchor["lineId"].is_number_unsigned() &&
         !anchor["lineId"].is_number_integer()) ||
        (!anchor["wrapRow"].is_number_unsigned() &&
         !anchor["wrapRow"].is_number_integer())) {
        return false;
    }
    const auto parse_unsigned = [](const nlohmann::json& value)
        -> std::optional<std::uint64_t> {
        if (value.is_number_unsigned()) {
            return value.get<std::uint64_t>();
        }
        if (value.is_number_integer()) {
            const auto selected = value.get<std::int64_t>();
            if (selected >= 0) {
                return static_cast<std::uint64_t>(selected);
            }
        }
        return std::nullopt;
    };
    const auto line_id = parse_unsigned(anchor["lineId"]);
    const auto wrap_row = parse_unsigned(anchor["wrapRow"]);
    if (!line_id.has_value() || !wrap_row.has_value() ||
        !line_index(*line_id).has_value() ||
        *wrap_row > std::numeric_limits<std::size_t>::max()) {
        return false;
    }
    const Anchor normalized = normalized_anchor(
        {*line_id, static_cast<std::size_t>(*wrap_row)});
    top_line_id_ = normalized.line_id;
    top_wrap_row_ = normalized.wrap_row;
    scroll_horizontal(static_cast<std::int64_t>(column) - horizontal_scroll_);
    if (wrap_value_ != TextWrap::None) {
        horizontal_scroll_ = 0;
    }
    if (follow_.get()) {
        set_follow(false);
    }
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

std::uint64_t TextView::scroll_line() const {
    return static_cast<std::uint64_t>(line_index(top_line_id_).value_or(0));
}

nlohmann::json TextView::scroll_anchor() const {
    return {{"lineId", top_line_id_}, {"wrapRow", top_wrap_row_}};
}

// The decoder may notify once per code point. Still invalidate changed
// lines immediately, but only wrap the final tail once per write.
void TextView::write_buffer(std::string_view bytes, bool replace) {
    const bool previous = std::exchange(defer_follow_, true);
    const auto revision = buffer_->revision();
    try {
        if (replace) {
            buffer_->set_text(bytes);
        } else {
            buffer_->append_bytes(bytes);
        }
    } catch (...) {
        defer_follow_ = previous;
        throw;
    }
    defer_follow_ = previous;
    if (!previous && following() && buffer_->revision() != revision) {
        scroll_to_bottom();
    }
}

void TextView::note_buffer_change(const TextBufferChange& change) {
    if (change.kind == TextBufferChangeKind::Reset) {
        wrap_cache_.clear();
        top_line_id_ = buffer_->line(0).id;
        top_wrap_row_ = 0;
        horizontal_scroll_ = 0;
        clear_selection();
    } else if (change.kind == TextBufferChangeKind::LineMutated) {
        wrap_cache_.invalidate_line(change.line_id);
    } else if (change.kind == TextBufferChangeKind::LineErased) {
        wrap_cache_.invalidate_line(change.line_id);
        const Anchor anchor = normalized_anchor({top_line_id_, top_wrap_row_});
        top_line_id_ = anchor.line_id;
        top_wrap_row_ = anchor.wrap_row;
    } else if (change.kind == TextBufferChangeKind::LinesEvicted) {
        const Anchor anchor = normalized_anchor({top_line_id_, top_wrap_row_});
        top_line_id_ = anchor.line_id;
        top_wrap_row_ = anchor.wrap_row;
    }
    if (change.kind == TextBufferChangeKind::Reset ||
        change.kind == TextBufferChangeKind::LineErased ||
        change.kind == TextBufferChangeKind::LinesEvicted) {
        prune_line_decorations();
    }
    search_revision_ = std::numeric_limits<std::uint64_t>::max();
    if (!defer_follow_ && following()) {
        scroll_to_bottom();
    }
    mark_invalidated(InvalidationClass::Measure);
}

void TextView::prune_line_decorations() {
    for (auto it = line_decorations_.begin(); it != line_decorations_.end();) {
        if (!buffer_->find_line(it->first).has_value()) {
            it = line_decorations_.erase(it);
        } else {
            ++it;
        }
    }
}

void TextView::rebuild_search() const {
    search_matches_.clear();
    search_truncated_ = false;
    if (!search_query_.empty()) {
        for (std::size_t i = 0; i < buffer_->size(); ++i) {
            const std::string line_text = buffer_->plain_line(i);
            const auto clusters = text::grapheme_clusters(line_text);
            const std::size_t remaining =
                kMaxSearchMatches - search_matches_.size();
            const auto occurrences = find_occurrences(
                line_text, search_query_, search_case_sensitive_, remaining);
            for (const auto& occurrence : occurrences) {
                search_matches_.push_back(TextSearchMatch{
                    buffer_->line(i).id,
                    grapheme_at_byte(clusters, occurrence.first),
                    grapheme_at_byte(clusters, occurrence.second)});
            }
            if (search_matches_.size() == kMaxSearchMatches) {
                search_truncated_ = true;
                break;
            }
        }
    }
    search_revision_ = buffer_->revision();
    if (search_matches_.empty()) {
        current_match_.reset();
    } else if (!current_match_.has_value() ||
               *current_match_ >= search_matches_.size()) {
        current_match_ = 0;
    }
}

void TextView::ensure_search_current() const {
    if (search_revision_ != buffer_->revision()) {
        rebuild_search();
    }
}

std::size_t TextView::search_match_count() const {
    ensure_search_current();
    return search_matches_.size();
}

bool TextView::jump_to_match(std::size_t index) {
    ensure_search_current();
    if (index >= search_matches_.size()) {
        return false;
    }
    current_match_ = index;
    const TextSearchMatch& match = search_matches_[index];
    const std::optional<std::size_t> line = line_index(match.line_id);
    if (!line.has_value()) {
        rebuild_search();
        return false;
    }
    prepare_wrap_cache();
    const auto& rows =
        wrap_cache_.rows(buffer_->line(*line), buffer_->plain_line(*line));
    std::size_t wrap_row = 0;
    for (std::size_t i = 0; i < rows.size(); ++i) {
        if (match.grapheme_start >= rows[i].grapheme_start &&
            match.grapheme_start <= rows[i].grapheme_end) {
            wrap_row = i;
            break;
        }
    }
    top_line_id_ = match.line_id;
    top_wrap_row_ = wrap_row;
    set_follow(false);
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

void TextView::announce_search() {
    if (!mounted()) {
        return;
    }
    emit_event("view.searched",
               {{"query", search_query_},
                {"match_count", search_matches_.size()},
                {"current", current_match_.has_value()
                                ? nlohmann::json(*current_match_ + 1)
                                : nlohmann::json(nullptr)},
                {"truncated", search_truncated_}});
}

bool TextView::search(std::string query, bool case_sensitive) {
    search_query_ = one_line(query);
    search_case_sensitive_ = case_sensitive;
    current_match_.reset();
    rebuild_search();
    const bool found = !search_matches_.empty();
    if (found) {
        jump_to_match(0);
    }
    announce_search();
    mark_invalidated(InvalidationClass::Semantics);
    return found;
}

bool TextView::search_next() {
    ensure_search_current();
    if (search_matches_.empty()) {
        announce_search();
        return false;
    }
    const std::size_t next =
        current_match_.has_value()
            ? (*current_match_ + 1) % search_matches_.size()
            : 0;
    const bool jumped = jump_to_match(next);
    announce_search();
    return jumped;
}

bool TextView::search_previous() {
    ensure_search_current();
    if (search_matches_.empty()) {
        announce_search();
        return false;
    }
    const std::size_t previous =
        !current_match_.has_value() || *current_match_ == 0
            ? search_matches_.size() - 1
            : *current_match_ - 1;
    const bool jumped = jump_to_match(previous);
    announce_search();
    return jumped;
}

std::optional<std::size_t>
TextView::location_line_index(TextLocation location) const {
    return line_index(location.line_id);
}

bool TextView::location_less(TextLocation left, TextLocation right) const {
    const std::optional<std::size_t> left_line = location_line_index(left);
    const std::optional<std::size_t> right_line = location_line_index(right);
    if (!left_line.has_value() || !right_line.has_value()) {
        return left.line_id < right.line_id;
    }
    return *left_line < *right_line ||
           (*left_line == *right_line && left.grapheme < right.grapheme);
}

bool TextView::has_selection() const {
    return selectable_.get() && selection_anchor_.has_value() &&
           selection_cursor_.has_value() &&
           *selection_anchor_ != *selection_cursor_ &&
           location_line_index(*selection_anchor_).has_value() &&
           location_line_index(*selection_cursor_).has_value();
}

std::pair<TextLocation, TextLocation> TextView::selection() const {
    if (!selection_anchor_.has_value() || !selection_cursor_.has_value()) {
        const TextLocation first{buffer_->line(0).id, 0};
        return {first, first};
    }
    return location_less(*selection_cursor_, *selection_anchor_)
               ? std::make_pair(*selection_cursor_, *selection_anchor_)
               : std::make_pair(*selection_anchor_, *selection_cursor_);
}

bool TextView::set_selection(TextLocation start, TextLocation end) {
    if (!selectable_.get()) {
        throw WidgetError("text-view.selection: selection is disabled");
    }
    const auto start_line = line_index(start.line_id);
    const auto end_line = line_index(end.line_id);
    if (!start_line.has_value() || !end_line.has_value() ||
        start.grapheme > text::grapheme_count(buffer_->plain_line(*start_line)) ||
        end.grapheme > text::grapheme_count(buffer_->plain_line(*end_line)) ||
        location_less(end, start)) {
        throw WidgetError("text-view.selection: range is invalid or unavailable");
    }
    if (start == end) {
        const bool changed = has_selection();
        clear_selection();
        return changed;
    }
    if (selection_anchor_ == start && selection_cursor_ == end) {
        return false;
    }
    selection_anchor_ = start;
    selection_cursor_ = end;
    pointer_selecting_ = false;
    set_interaction("selecting", "selecting");
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

void TextView::clear_selection() {
    selection_anchor_.reset();
    selection_cursor_.reset();
    pointer_selecting_ = false;
    set_interaction("selecting", "idle");
    mark_invalidated(InvalidationClass::Paint);
}

std::string TextView::line_slice(std::size_t line, std::size_t begin,
                                 std::size_t end) const {
    const std::string value = buffer_->plain_line(line);
    const auto clusters = text::grapheme_clusters(value);
    begin = std::min(begin, clusters.size());
    end = std::min(end, clusters.size());
    const std::size_t byte_begin = byte_at_grapheme(value, clusters, begin);
    const std::size_t byte_end = byte_at_grapheme(value, clusters, end);
    return value.substr(byte_begin, byte_end - byte_begin);
}

std::string TextView::selected_text() const {
    if (!has_selection()) {
        return {};
    }
    const auto range = selection();
    const std::size_t first = *line_index(range.first.line_id);
    const std::size_t last = *line_index(range.second.line_id);
    std::string out;
    for (std::size_t line = first; line <= last; ++line) {
        if (line != first) {
            out.push_back('\n');
        }
        const std::size_t count =
            text::grapheme_count(buffer_->plain_line(line));
        const std::size_t begin = line == first ? range.first.grapheme : 0;
        const std::size_t end = line == last ? range.second.grapheme : count;
        out += line_slice(line, begin, end);
    }
    return out;
}

bool TextView::copy_selection() {
    if (!has_selection() || clipboard_ == nullptr) {
        diagnose(command_error("copy", clipboard_ == nullptr
                                           ? "clipboard is unavailable"
                                           : "selection is empty"));
        return false;
    }
    if (!clipboard_->write(selected_text())) {
        diagnose(command_error("copy", "clipboard write failed"));
        return false;
    }
    return true;
}

std::int32_t TextView::row_text_x(const VisibleRow& row) const {
    const std::int32_t left =
        content_rect().origin.x + static_cast<std::int32_t>(gutter_width());
    if (wrap_value_ == TextWrap::None && horizontal_scroll_ != 0) {
        return left;
    }
    const std::int32_t available = static_cast<std::int32_t>(text_width());
    const std::int32_t used = static_cast<std::int32_t>(std::min<std::uint32_t>(
        text::text_width(row.row.text), static_cast<std::uint32_t>(available)));
    if (align_value_ == TextAlign::Center) {
        return left + (available - used) / 2;
    }
    if (align_value_ == TextAlign::Right) {
        return left + available - used;
    }
    return left;
}

std::optional<TextLocation> TextView::location_at(Point point) const {
    if (!selectable_.get() || !content_rect().contains(point)) {
        return std::nullopt;
    }
    const std::vector<VisibleRow> rows = visible_rows();
    const std::int32_t row_index = point.y - content_rect().origin.y;
    if (row_index < 0 || static_cast<std::size_t>(row_index) >= rows.size()) {
        return std::nullopt;
    }
    const VisibleRow& row = rows[static_cast<std::size_t>(row_index)];
    const std::string value = buffer_->plain_line(row.line_index);
    const std::string_view value_view(value);
    const auto clusters = text::grapheme_clusters(value);
    const std::int64_t clicked =
        static_cast<std::int64_t>(point.x - row_text_x(row)) +
        (wrap_value_ == TextWrap::None ? horizontal_scroll_ : 0u);
    if (clicked <= 0) {
        return TextLocation{buffer_->line(row.line_index).id,
                            row.row.grapheme_start};
    }
    std::uint32_t cell = 0;
    for (std::size_t i = row.row.grapheme_start;
         i < row.row.grapheme_end && i < clusters.size(); ++i) {
        const std::string_view cluster =
            value_view.substr(clusters[i].byte_offset, clusters[i].byte_length);
        const std::uint32_t width = std::max<std::uint32_t>(
            1, static_cast<std::uint32_t>(text::grapheme_width(cluster)));
        if (clicked < static_cast<std::int64_t>(cell + width)) {
            return TextLocation{buffer_->line(row.line_index).id,
                                clicked - cell >= (width + 1) / 2 ? i + 1 : i};
        }
        cell += width;
    }
    return TextLocation{buffer_->line(row.line_index).id, row.row.grapheme_end};
}

void TextView::paint_row(Painter& painter, const VisibleRow& row,
                         std::int32_t y) const {
    const TextLine& source = buffer_->line(row.line_index);
    const auto decoration = line_decorations_.find(source.id);
    Style base = resolved_style();
    if (decoration != line_decorations_.end()) {
        base = base.merge(
            resolved_part_style("line-" + decoration->second.line_class));
    }
    const text::StyledText styled =
        parse_ansi_.get()
            ? text::sanitize_sgr(source.bytes, base)
            : text::StyledText{buffer_->plain_line(row.line_index), {}};
    const std::string& value = styled.text;
    const std::string_view value_view(value);
    const auto clusters = text::grapheme_clusters(value);
    std::vector<Style> styles(clusters.size(), base);

    for (const text::StyledTextSpan& span : styled.spans) {
        const std::size_t begin = grapheme_at_byte(clusters, span.byte_offset);
        const std::size_t end =
            grapheme_at_byte(clusters, span.byte_offset + span.byte_length);
        for (std::size_t i = begin; i < end && i < styles.size(); ++i) {
            styles[i] = span.style;
        }
    }
    for (const TextHighlightRule& rule : highlights_) {
        const Style rule_style = resolved_part_style("highlight-" + rule.name);
        const auto occurrences = find_occurrences(
            value, rule.needle, rule.case_sensitive, kDefaultTextLineBytes + 1);
        for (const auto& occurrence : occurrences) {
            const std::size_t begin =
                grapheme_at_byte(clusters, occurrence.first);
            const std::size_t end =
                grapheme_at_byte(clusters, occurrence.second);
            for (std::size_t i = begin; i < end && i < styles.size(); ++i) {
                styles[i] = styles[i].merge(rule_style);
            }
        }
    }
    if (decoration != line_decorations_.end()) {
        for (const TextDecorationSpan& span : decoration->second.spans) {
            const Style span_style =
                resolved_part_style("span-" + span.style_part);
            for (std::size_t i = span.grapheme_start;
                 i < span.grapheme_end && i < styles.size(); ++i) {
                styles[i] = styles[i].merge(span_style);
            }
        }
    }
    ensure_search_current();
    Style match_style = resolved_part_style("match");
    match_style.attrs = match_style.attrs.with(Attr::Underline);
    for (std::size_t match_index = 0; match_index < search_matches_.size();
         ++match_index) {
        const TextSearchMatch& match = search_matches_[match_index];
        if (match.line_id != source.id) {
            continue;
        }
        Style effective = match_style;
        if (current_match_.has_value() && *current_match_ == match_index) {
            effective.attrs = effective.attrs.with(Attr::Reverse);
        }
        for (std::size_t i = match.grapheme_start;
             i < match.grapheme_end && i < styles.size(); ++i) {
            styles[i] = styles[i].merge(effective);
        }
    }
    if (has_selection()) {
        const auto range = selection();
        const std::size_t first = *line_index(range.first.line_id);
        const std::size_t last = *line_index(range.second.line_id);
        if (row.line_index >= first && row.line_index <= last) {
            const std::size_t begin =
                row.line_index == first ? range.first.grapheme : 0;
            const std::size_t end = row.line_index == last
                                        ? range.second.grapheme
                                        : clusters.size();
            Style selected = resolved_part_style("selection");
            selected.attrs = selected.attrs.with(Attr::Reverse);
            for (std::size_t i = begin; i < end && i < styles.size(); ++i) {
                styles[i] = styles[i].merge(selected);
            }
        }
    }

    if (line_numbers_.get() && row.wrap_index == 0) {
        const std::string number = std::to_string(row.line_index + 1);
        const std::int32_t gutter = static_cast<std::int32_t>(gutter_width());
        const Point origin{
            content_rect().origin.x +
                std::max<std::int32_t>(0, gutter - 1 - number.size()),
            y};
        Style line_style = resolved_part_style("line-number");
        line_style.attrs = line_style.attrs.with(Attr::Dim);
        painter.write_text(origin, number, line_style);
    }

    std::int32_t x = row_text_x(row);
    std::uint32_t row_cell = 0;
    const std::uint32_t skip =
        wrap_value_ == TextWrap::None ? horizontal_scroll_ : 0;
    const std::int32_t right = content_rect().right();
    for (std::size_t i = row.row.grapheme_start;
         i < row.row.grapheme_end && i < clusters.size(); ++i) {
        const std::string_view cluster =
            value_view.substr(clusters[i].byte_offset, clusters[i].byte_length);
        const std::uint32_t width = std::max<std::uint32_t>(
            1, static_cast<std::uint32_t>(text::grapheme_width(cluster)));
        if (row_cell + width <= skip) {
            row_cell += width;
            continue;
        }
        if (row_cell < skip) {
            row_cell += width;
            continue;
        }
        const std::int32_t draw_x =
            x + static_cast<std::int32_t>(row_cell - skip);
        if (draw_x + static_cast<std::int32_t>(width) > right) {
            break;
        }
        painter.write_text(Point{draw_x, y}, cluster, styles[i]);
        row_cell += width;
    }
}

void TextView::paint_content(Painter& painter) const {
    const Rect content = content_rect();
    if (content.empty()) {
        return;
    }
    painter.fill(content, resolved_style());
    const std::vector<VisibleRow> rows = visible_rows();
    for (std::size_t i = 0; i < rows.size(); ++i) {
        paint_row(painter, rows[i],
                  content.origin.y + static_cast<std::int32_t>(i));
    }
}

Size TextView::on_measure(layout::LayoutContext&, Size available) {
    return available;
}

void TextView::on_arrange(layout::LayoutContext&, Rect) {
    prepare_wrap_cache();
    const Anchor anchor = normalized_anchor({top_line_id_, top_wrap_row_});
    top_line_id_ = anchor.line_id;
    top_wrap_row_ = anchor.wrap_row;
    if (following()) {
        scroll_to_bottom();
    }
}

std::vector<std::string> TextView::style_parts() const {
    std::vector<std::string> parts{"line-number", "match", "selection"};
    for (const TextHighlightRule& rule : highlights_) {
        parts.push_back("highlight-" + rule.name);
    }
    std::set<std::string> dynamic;
    for (const auto& [_, decoration] : line_decorations_) {
        dynamic.insert("line-" + decoration.line_class);
        for (const TextDecorationSpan& span : decoration.spans) {
            dynamic.insert("span-" + span.style_part);
        }
    }
    parts.insert(parts.end(), dynamic.begin(), dynamic.end());
    return parts;
}

void TextView::on_enter_presentation_state(PresentationState state) {
    if (state == PresentationState::Empty) {
        clear_selection();
    }
}

void TextView::diagnose(std::string message) const {
    if (tree() != nullptr) {
        tree()->diagnose(std::move(message));
    }
}

void TextView::register_commands() {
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
    ensure("view.scroll_line", "Scroll text by rows",
           {{"delta", commands::ArgKind::Integer, true}});
    ensure("view.scroll_to", "Scroll text to a position",
           {{"offset", commands::ArgKind::Object, false},
            {"anchor", commands::ArgKind::Any, false},
            {"column", commands::ArgKind::Integer, false}});
    ensure("view.scroll_page", "Scroll text by pages",
           {{"delta", commands::ArgKind::Integer, true}});
    ensure("view.scroll_document", "Scroll to document edge",
           {{"edge", commands::ArgKind::String, true}});
    ensure("view.scroll_horizontal", "Scroll text horizontally",
           {{"delta", commands::ArgKind::Integer, true}});
    ensure("view.search", "Search text",
           {{"query", commands::ArgKind::String, true},
            {"case_sensitive", commands::ArgKind::Boolean, false}});
    ensure("view.search_next", "Next text match");
    ensure("view.search_prev", "Previous text match");
    ensure("view.toggle_wrap", "Cycle text wrapping");
    ensure("view.follow_toggle", "Toggle text following");
    ensure("model.export", "Export model content", model_export_command_schema());
    ensure("text.copy", "Copy text");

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
                        "text view was destroyed");
                }
                return handler(context);
            }));
    };
    add("view.scroll_line", [this](const commands::CommandContext& context) {
        scroll_rows(context.args.value<std::int64_t>("delta", 0));
        return commands::CommandResult::completed();
    });
    add(
        "view.scroll_to",
        [this](const commands::CommandContext& context) {
            std::string error;
            const auto request = parse_scroll_to(context.args, error);
            if (!request.has_value()) {
                return commands::CommandResult::failed(
                    command_error("scroll_to", error));
            }
            if (request->row.has_value()) {
                scroll_to_line(*request->row, request->column);
            } else if (!scroll_to_anchor(request->anchor, request->column)) {
                return commands::CommandResult::failed(command_error(
                    "scroll_to", "anchor is unavailable for this text view"));
            }
            return commands::CommandResult::completed(
                {{"offset",
                  {{"row", scroll_line()},
                   {"column", horizontal_scroll_}}},
                 {"anchor", scroll_anchor()}});
        },
        [this](const commands::CommandContext&) {
            return scrollable_content();
        });
    add("view.scroll_page", [this](const commands::CommandContext& context) {
        scroll_pages(context.args.value<std::int64_t>("delta", 0));
        return commands::CommandResult::completed();
    });
    add("view.scroll_document",
        [this](const commands::CommandContext& context) {
            const std::string edge = context.args.value("edge", "");
            if (edge != "start" && edge != "end") {
                return commands::CommandResult::failed(command_error(
                    "scroll_document", "edge must be start or end"));
            }
            scroll_document(edge == "end");
            return commands::CommandResult::completed();
        });
    add(
        "view.scroll_horizontal",
        [this](const commands::CommandContext& context) {
            scroll_horizontal(context.args.value<std::int64_t>("delta", 0));
            return commands::CommandResult::completed();
        },
        [this](const commands::CommandContext&) {
            return wrap_value_ == TextWrap::None;
        });
    add("view.search", [this](const commands::CommandContext& context) {
        search(context.args.value("query", ""),
               context.args.value("case_sensitive", false));
        return commands::CommandResult::completed(
            {{"match_count", search_match_count()},
             {"truncated", search_truncated_}});
    });
    add("view.search_next", [this](const commands::CommandContext&) {
        return search_next() ? commands::CommandResult::completed()
                             : commands::CommandResult::failed(
                                   command_error("search_next", "no matches"));
    });
    add("view.search_prev", [this](const commands::CommandContext&) {
        return search_previous()
                   ? commands::CommandResult::completed()
                   : commands::CommandResult::failed(
                         command_error("search_prev", "no matches"));
    });
    add("view.toggle_wrap", [this](const commands::CommandContext&) {
        const TextWrap next = wrap_value_ == TextWrap::None   ? TextWrap::Char
                              : wrap_value_ == TextWrap::Char ? TextWrap::Word
                                                              : TextWrap::None;
        set_wrap(next);
        return commands::CommandResult::completed({{"wrap", to_string(next)}});
    });
    add("view.follow_toggle", [this](const commands::CommandContext&) {
        set_follow(!following());
        return commands::CommandResult::completed({{"following", following()}});
    });
    add(
        "model.export",
        [this](const commands::CommandContext& context) {
            return export_controller_.start(
                context, address(), [this](persistence::ExportScope) {
                    persistence::ExportDataset dataset;
                    dataset.records.push_back(export_text());
                    dataset.validate();
                    return dataset;
                });
        },
        [this](const commands::CommandContext&) {
            return export_controller_.available();
        });
    add(
        "text.copy",
        [this](const commands::CommandContext&) {
            return copy_selection() ? commands::CommandResult::completed()
                                    : commands::CommandResult::failed(
                                          command_error("copy", "copy failed"));
        },
        [this](const commands::CommandContext&) {
            return has_selection() && clipboard_ != nullptr;
        });
}

void TextView::register_input_handlers() {
    if (router_ == nullptr) {
        return;
    }
    std::weak_ptr<int> guard = alive_;
    router_handlers_.push_back(router_->add_handler(
        *this, "input.key.pressed",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::string key = context.event().payload.value("key", "");
            bool handled = true;
            if (key == "Up") {
                context.dispatch_command("view.scroll_line", {{"delta", -1}});
            } else if (key == "Down") {
                context.dispatch_command("view.scroll_line", {{"delta", 1}});
            } else if (key == "PageUp") {
                context.dispatch_command("view.scroll_page", {{"delta", -1}});
            } else if (key == "PageDown") {
                context.dispatch_command("view.scroll_page", {{"delta", 1}});
            } else if (key == "Home" || key == "Ctrl+Home") {
                context.dispatch_command("view.scroll_document",
                                         {{"edge", "start"}});
            } else if (key == "End" || key == "Ctrl+End") {
                context.dispatch_command("view.scroll_document",
                                         {{"edge", "end"}});
            } else if (key == "Left") {
                context.dispatch_command("view.scroll_horizontal",
                                         {{"delta", -1}});
            } else if (key == "Right") {
                context.dispatch_command("view.scroll_horizontal",
                                         {{"delta", 1}});
            } else if (key == "F3") {
                context.dispatch_command("view.search_next");
            } else if (key == "Shift+F3") {
                context.dispatch_command("view.search_prev");
            } else if (key == "Ctrl+W") {
                context.dispatch_command("view.toggle_wrap");
            } else if (key == "Ctrl+C") {
                if (has_selection()) {
                    context.dispatch_command("text.copy");
                    clear_selection();
                } else {
                    handled = false;
                }
            } else {
                handled = false;
            }
            if (handled) {
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.wheel",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::int64_t delta =
                context.event().payload.value<std::int64_t>("delta_y", 0);
            if (delta != 0) {
                scroll_rows(-delta * kWheelRows);
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.pressed",
        [this, guard](events::EventContext& context) {
            if (guard.expired() || !selectable_.get()) {
                return;
            }
            const auto location =
                location_at(Point{context.event().payload.value("x", 0),
                                  context.event().payload.value("y", 0)});
            if (location.has_value()) {
                selection_anchor_ = location;
                selection_cursor_ = location;
                pointer_selecting_ = true;
                set_interaction("selecting", "selecting");
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.moved",
        [this, guard](events::EventContext& context) {
            if (guard.expired() || !pointer_selecting_) {
                return;
            }
            const auto location =
                location_at(Point{context.event().payload.value("x", 0),
                                  context.event().payload.value("y", 0)});
            if (location.has_value()) {
                selection_cursor_ = location;
                mark_invalidated(InvalidationClass::Paint);
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.released",
        [this, guard](events::EventContext& context) {
            if (!guard.expired() && pointer_selecting_) {
                pointer_selecting_ = false;
                set_interaction("selecting",
                                has_selection() ? "selecting" : "idle");
                context.mark_handled();
            }
        }));
}

void TextView::on_mount() {
    commands_ = tree() != nullptr ? tree()->command_registry() : nullptr;
    router_ = tree() != nullptr ? tree()->router() : nullptr;
    clipboard_ = tree() != nullptr ? tree()->clipboard_service() : nullptr;
    if (tree() != nullptr && commands_ != nullptr &&
        tree()->export_service() != nullptr &&
        tree()->operator_audit_log() != nullptr) {
        export_controller_.attach(
            tree()->queue(), *commands_, *tree()->export_service(),
            *tree()->operator_audit_log(), tree()->scheduler(), widget_scope(),
            "text-view");
    }
    register_commands();
    register_input_handlers();
    set_interaction("following", following() ? "following" : "paused");
}

void TextView::on_unmount() { detach_runtime_services(); }

void TextView::detach_runtime_services() {
    export_controller_.detach("text view was unmounted");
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
    clipboard_ = nullptr;
    pointer_selecting_ = false;
}

nlohmann::json TextView::inspect() const {
    ensure_search_current();
    nlohmann::json out = DataWidget::inspect();
    const auto range = selection();
    out["accessibility"] = {
        {"role", "log"},
        {"read_only", true},
        {"value", buffer_->text()},
        {"description",
         search_query_.empty()
             ? nlohmann::json(nullptr)
             : nlohmann::json(std::to_string(search_matches_.size()) +
                              " matches for " + search_query_)},
    };
    out["text_view"] = {
        {"wrap", wrap_.get()},
        {"align", align_.get()},
        {"following", following()},
        {"line_numbers", line_numbers_.get()},
        {"parse_ansi", parse_ansi_.get()},
        {"selectable", selectable_.get()},
        {"line_count", buffer_->size()},
        {"buffer_revision", buffer_->revision()},
        {"dropped_lines", buffer_->dropped_lines()},
        {"truncated_lines", buffer_->truncated_lines()},
        {"replacement_codepoints", buffer_->replacement_codepoints()},
        {"nul_codepoints", buffer_->nul_codepoints()},
        {"line_decorations", line_decorations_.size()},
        {"decoration_spans",
         std::accumulate(line_decorations_.begin(), line_decorations_.end(),
                         std::size_t{0},
                         [](std::size_t count, const auto& item) {
                             return count + item.second.spans.size();
                         })},
        {"scroll_anchor",
         {{"line_id", top_line_id_}, {"wrap_row", top_wrap_row_}}},
        {"horizontal_scroll", horizontal_scroll_},
        {"search_query", search_query_},
        {"search_match_count", search_matches_.size()},
        {"search_current", current_match_.has_value()
                               ? nlohmann::json(*current_match_ + 1)
                               : nlohmann::json(nullptr)},
        {"search_truncated", search_truncated_},
        {"selection_start",
         {{"line_id", range.first.line_id},
          {"grapheme", range.first.grapheme}}},
        {"selection_end",
         {{"line_id", range.second.line_id},
          {"grapheme", range.second.grapheme}}},
        {"wrap_cache",
         {{"entries", wrap_cache_.entry_count()},
          {"hits", wrap_cache_.stats().hits},
          {"misses", wrap_cache_.stats().misses},
          {"line_invalidations", wrap_cache_.stats().line_invalidations},
          {"layout_invalidations", wrap_cache_.stats().layout_invalidations}}},
    };
    return out;
}

} // namespace avui::widgets
