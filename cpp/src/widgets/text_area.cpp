// TextArea implementation — file 05 §6.2.4 (AVUI-WID-015).
#include <avui/widgets/text_area.hpp>

#include <algorithm>
#include <cctype>
#include <limits>
#include <set>
#include <utility>

#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaxQueryBytes = 1024;
constexpr std::size_t kMaxQueryScanBytes = 4 * kMaxQueryBytes;
constexpr std::size_t kMaxMatches = 100000;
constexpr std::size_t kMaxHighlightRules = 64;
constexpr std::size_t kMaxStylePartBytes = 256;
constexpr std::uint64_t kMaxNavigationSteps = 1000000;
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
    return "text-area." + std::string(action) + ": " + std::string(detail);
}

} // namespace

WidgetConfig TextArea::area_config(WidgetConfig config) {
    if (config.type_name == "Widget") {
        config.type_name = "TextArea";
    }
    if (config.style_role.empty()) {
        config.style_role = "text-view";
    }
    config.focusable = true;
    return config;
}

TextArea::TextArea(WidgetConfig config)
    : TextArea(std::move(config), std::make_shared<TextBuffer>()) {}

TextArea::TextArea(WidgetConfig config, std::shared_ptr<TextBuffer> buffer)
    : Widget(area_config(std::move(config))), buffer_(std::move(buffer)),
      wrap_(&properties(), "wrap",
            [] {
                PropertyDeclaration<std::string> declaration;
                declaration.initial = "word";
                declaration.invalidation = InvalidationClass::Measure;
                declaration.normalize = [](const std::string& value) {
                    TextWrap parsed;
                    if (!text_wrap_from_string(value, parsed)) {
                        throw PropertyError(
                            "text-area.wrap: expected none, char, or word");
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
                          "text-area.align: expected left, center, or right");
                  }
                  return value;
              };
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
      selectable_(&properties(), "selectable", [] {
          PropertyDeclaration<bool> declaration;
          declaration.initial = true;
          declaration.invalidation = InvalidationClass::Semantics;
          declaration.config_eligible = true;
          return declaration;
      }()) {
    if (buffer_ == nullptr) {
        throw WidgetError("text-area.buffer: buffer must not be null");
    }
    cursor_ = TextLocation{buffer_->line(0).id, 0};
    top_line_id_ = cursor_.line_id;
    declare_interaction_dimension("editing", {"idle", "editing"}, "idle");
    declare_interaction_dimension("selecting", {"idle", "selecting"}, "idle");
    declare_persistence_field(PersistenceField{
        "scroll_anchor",
        "object",
        {{"line_id", top_line_id_}, {"wrap_row", top_wrap_row_}},
        Sensitivity::Public,
        {}});

    wrap_.add_observer([this](const std::string&, const std::string& value) {
        text_wrap_from_string(value, wrap_value_);
        if (wrap_value_ != TextWrap::None) {
            horizontal_scroll_ = 0;
        }
        prepare_wrap_cache();
        ensure_cursor_visible();
    });
    align_.add_observer([this](const std::string&, const std::string& value) {
        text_align_from_string(value, align_value_);
    });
    line_numbers_.add_observer([this](const bool&, const bool&) {
        prepare_wrap_cache();
        ensure_cursor_visible();
    });
    selectable_.add_observer([this](const bool&, const bool& enabled) {
        if (!enabled) {
            clear_selection();
        }
    });
    buffer_observer_ = buffer_->add_observer(
        [this](const TextBufferChange& change) { note_buffer_change(change); });
}

TextArea::~TextArea() {
    detach_runtime_services();
    if (buffer_ != nullptr && buffer_observer_ != 0) {
        buffer_->remove_observer(buffer_observer_);
    }
}

void TextArea::set_wrap(TextWrap value) { wrap_.set(to_string(value)); }

void TextArea::set_align(TextAlign value) { align_.set(to_string(value)); }

bool TextArea::valid_highlight_name(std::string_view name) {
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

std::string TextArea::one_line(std::string_view value) {
    std::string out =
        text::sanitize(bounded_utf8_prefix(value, kMaxQueryScanBytes));
    std::replace(out.begin(), out.end(), '\n', ' ');
    if (out.size() > kMaxQueryBytes) {
        const auto clusters = text::grapheme_clusters(out);
        std::size_t end = 0;
        for (const auto& cluster : clusters) {
            const std::size_t next = cluster.byte_offset + cluster.byte_length;
            if (next > kMaxQueryBytes) {
                break;
            }
            end = next;
        }
        out.resize(end);
    }
    return out;
}

bool TextArea::set_highlights(std::vector<TextHighlightRule> rules,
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
        if (!valid_highlight_name(rule.name) || rule.needle.empty() ||
            !names.insert(rule.name).second) {
            if (error != nullptr) {
                *error = "highlight rules need unique identifier names and "
                         "non-empty needles";
            }
            return false;
        }
    }
    highlights_ = std::move(rules);
    mark_invalidated(InvalidationClass::Style);
    return true;
}

std::optional<std::size_t>
TextArea::location_line_index(TextLocation location) const {
    return buffer_->find_line(location.line_id);
}

bool TextArea::location_less(TextLocation left, TextLocation right) const {
    const auto left_line = location_line_index(left);
    const auto right_line = location_line_index(right);
    if (!left_line.has_value() || !right_line.has_value()) {
        return left.line_id < right.line_id;
    }
    return *left_line < *right_line ||
           (*left_line == *right_line && left.grapheme < right.grapheme);
}

std::size_t TextArea::gutter_width() const {
    if (!line_numbers_.get()) {
        return 0;
    }
    std::size_t digits = 1;
    for (std::size_t value = buffer_->size(); value >= 10; value /= 10) {
        ++digits;
    }
    return digits + 1;
}

std::size_t TextArea::text_width() const {
    const std::int32_t width =
        content_rect().size.width - static_cast<std::int32_t>(gutter_width());
    return static_cast<std::size_t>(std::max<std::int32_t>(0, width));
}

void TextArea::prepare_wrap_cache() const {
    wrap_cache_.set_layout(wrap_value_,
                           static_cast<std::int32_t>(text_width()));
}

TextArea::Anchor TextArea::normalized_anchor(Anchor anchor) const {
    prepare_wrap_cache();
    std::optional<std::size_t> index = buffer_->find_line(anchor.line_id);
    if (!index.has_value()) {
        index = 0;
        anchor.line_id = buffer_->line(0).id;
        anchor.wrap_row = 0;
    }
    const auto& rows =
        wrap_cache_.rows(buffer_->line(*index), buffer_->plain_line(*index));
    anchor.wrap_row =
        rows.empty() ? 0 : std::min(anchor.wrap_row, rows.size() - 1);
    return anchor;
}

bool TextArea::step_anchor(Anchor& anchor, int direction) const {
    anchor = normalized_anchor(anchor);
    const std::size_t index = *buffer_->find_line(anchor.line_id);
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
        anchor = Anchor{buffer_->line(index + 1).id, 0};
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

bool TextArea::scrollable_content() const {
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

bool TextArea::anchor_less(Anchor left, Anchor right) const {
    left = normalized_anchor(left);
    right = normalized_anchor(right);
    const std::size_t left_line = *buffer_->find_line(left.line_id);
    const std::size_t right_line = *buffer_->find_line(right.line_id);
    return left_line < right_line ||
           (left_line == right_line && left.wrap_row < right.wrap_row);
}

TextArea::Anchor TextArea::cursor_anchor() const {
    const std::size_t line = *buffer_->find_line(cursor_.line_id);
    const auto& rows =
        wrap_cache_.rows(buffer_->line(line), buffer_->plain_line(line));
    for (std::size_t index = 0; index < rows.size(); ++index) {
        if (cursor_.grapheme < rows[index].grapheme_end ||
            index + 1 == rows.size()) {
            return Anchor{cursor_.line_id, index};
        }
    }
    return Anchor{cursor_.line_id, 0};
}

std::uint32_t TextArea::cursor_row_cell() const {
    const std::size_t line = *buffer_->find_line(cursor_.line_id);
    const std::string value = buffer_->plain_line(line);
    const auto clusters = text::grapheme_clusters(value);
    const Anchor anchor = cursor_anchor();
    const auto& rows = wrap_cache_.rows(buffer_->line(line), value);
    std::uint32_t cell = 0;
    for (std::size_t index = rows[anchor.wrap_row].grapheme_start;
         index < cursor_.grapheme && index < clusters.size(); ++index) {
        cell += std::max<std::uint32_t>(
            1, text::grapheme_width(value.substr(clusters[index].byte_offset,
                                                 clusters[index].byte_length)));
    }
    return cell;
}

TextLocation TextArea::location_on_row(const Anchor& requested,
                                       std::uint32_t target_cell) const {
    const Anchor anchor = normalized_anchor(requested);
    const std::size_t line = *buffer_->find_line(anchor.line_id);
    const std::string value = buffer_->plain_line(line);
    const auto clusters = text::grapheme_clusters(value);
    const auto& rows = wrap_cache_.rows(buffer_->line(line), value);
    const WrappedTextRow& row = rows[anchor.wrap_row];
    std::uint32_t cell = 0;
    for (std::size_t index = row.grapheme_start;
         index < row.grapheme_end && index < clusters.size(); ++index) {
        const std::uint32_t width = std::max<std::uint32_t>(
            1, text::grapheme_width(value.substr(clusters[index].byte_offset,
                                                 clusters[index].byte_length)));
        if (target_cell < cell + width) {
            return TextLocation{
                anchor.line_id,
                target_cell - cell >= (width + 1) / 2 ? index + 1 : index};
        }
        cell += width;
    }
    return TextLocation{anchor.line_id, row.grapheme_end};
}

std::vector<TextArea::VisibleRow> TextArea::visible_rows() const {
    std::vector<VisibleRow> out;
    const std::size_t height = static_cast<std::size_t>(
        std::max<std::int32_t>(0, content_rect().size.height));
    if (height == 0 || text_width() == 0) {
        return out;
    }
    Anchor anchor = normalized_anchor({top_line_id_, top_wrap_row_});
    while (out.size() < height) {
        const auto line = buffer_->find_line(anchor.line_id);
        if (!line.has_value()) {
            break;
        }
        const auto& rows =
            wrap_cache_.rows(buffer_->line(*line), buffer_->plain_line(*line));
        out.push_back(
            VisibleRow{*line, anchor.wrap_row, rows[anchor.wrap_row]});
        if (!step_anchor(anchor, 1)) {
            break;
        }
    }
    return out;
}

std::int32_t TextArea::row_text_x(const VisibleRow& row) const {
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

std::optional<TextLocation> TextArea::location_at(Point point) const {
    if (!content_rect().contains(point)) {
        return std::nullopt;
    }
    const auto rows = visible_rows();
    const std::int32_t y = point.y - content_rect().origin.y;
    if (y < 0 || static_cast<std::size_t>(y) >= rows.size()) {
        return std::nullopt;
    }
    const VisibleRow& row = rows[static_cast<std::size_t>(y)];
    const std::int64_t clicked =
        static_cast<std::int64_t>(point.x - row_text_x(row)) +
        (wrap_value_ == TextWrap::None ? horizontal_scroll_ : 0u);
    return location_on_row(
        Anchor{buffer_->line(row.line_index).id, row.wrap_index},
        static_cast<std::uint32_t>(std::max<std::int64_t>(0, clicked)));
}

void TextArea::clamp_cursor() {
    std::optional<std::size_t> line = buffer_->find_line(cursor_.line_id);
    if (!line.has_value()) {
        cursor_ = TextLocation{buffer_->line(0).id, 0};
        line = 0;
    }
    cursor_.grapheme = std::min(
        cursor_.grapheme, text::grapheme_count(buffer_->plain_line(*line)));
    if (selection_anchor_.has_value() &&
        !buffer_->find_line(selection_anchor_->line_id).has_value()) {
        selection_anchor_.reset();
    }
}

void TextArea::ensure_cursor_visible() {
    if (content_rect().empty() || text_width() == 0) {
        return;
    }
    prepare_wrap_cache();
    clamp_cursor();
    Anchor top = normalized_anchor({top_line_id_, top_wrap_row_});
    const Anchor cursor_row = cursor_anchor();
    const auto rows = visible_rows();
    if (anchor_less(cursor_row, top)) {
        top = cursor_row;
    } else if (rows.empty() ||
               anchor_less(Anchor{buffer_->line(rows.back().line_index).id,
                                  rows.back().wrap_index},
                           cursor_row)) {
        top = cursor_row;
        const std::int32_t height =
            std::max<std::int32_t>(1, content_rect().size.height);
        for (std::int32_t i = 1; i < height; ++i) {
            if (!step_anchor(top, -1)) {
                break;
            }
        }
    }
    top_line_id_ = top.line_id;
    top_wrap_row_ = top.wrap_row;

    if (wrap_value_ == TextWrap::None) {
        const std::uint32_t cell = cursor_row_cell();
        const std::uint32_t width = static_cast<std::uint32_t>(text_width());
        if (cell < horizontal_scroll_) {
            horizontal_scroll_ = cell;
        } else if (width != 0 && cell >= horizontal_scroll_ + width) {
            horizontal_scroll_ = cell - width + 1;
        }
    }
}

void TextArea::set_cursor(TextLocation location, bool extend_selection) {
    const TextLocation previous = cursor_;
    const auto line = buffer_->find_line(location.line_id);
    if (!line.has_value()) {
        return;
    }
    location.grapheme = std::min(
        location.grapheme, text::grapheme_count(buffer_->plain_line(*line)));
    if (extend_selection && selectable_.get()) {
        if (!selection_anchor_.has_value()) {
            selection_anchor_ = previous;
        }
    } else {
        selection_anchor_.reset();
    }
    cursor_ = location;
    preferred_cell_.reset();
    ensure_cursor_visible();
    set_interaction("selecting", has_selection() ? "selecting" : "idle");
    mark_invalidated(InvalidationClass::Paint);
}

bool TextArea::has_selection() const {
    return selectable_.get() && selection_anchor_.has_value() &&
           *selection_anchor_ != cursor_ &&
           location_line_index(*selection_anchor_).has_value();
}

std::pair<TextLocation, TextLocation> TextArea::selection() const {
    if (!selection_anchor_.has_value()) {
        return {cursor_, cursor_};
    }
    return location_less(cursor_, *selection_anchor_)
               ? std::make_pair(cursor_, *selection_anchor_)
               : std::make_pair(*selection_anchor_, cursor_);
}

void TextArea::select_all() {
    if (!selectable_.get()) {
        return;
    }
    selection_anchor_ = TextLocation{buffer_->line(0).id, 0};
    const std::size_t last = buffer_->size() - 1;
    cursor_ = TextLocation{buffer_->line(last).id,
                           text::grapheme_count(buffer_->plain_line(last))};
    preferred_cell_.reset();
    ensure_cursor_visible();
    set_interaction("selecting", "selecting");
    mark_invalidated(InvalidationClass::Paint);
}

void TextArea::clear_selection() {
    selection_anchor_.reset();
    pointer_selecting_ = false;
    set_interaction("selecting", "idle");
    mark_invalidated(InvalidationClass::Paint);
}

std::string TextArea::line_slice(std::size_t line, std::size_t begin,
                                 std::size_t end) const {
    const std::string value = buffer_->plain_line(line);
    const auto clusters = text::grapheme_clusters(value);
    begin = std::min(begin, clusters.size());
    end = std::min(end, clusters.size());
    const std::size_t byte_begin = byte_at_grapheme(value, clusters, begin);
    const std::size_t byte_end = byte_at_grapheme(value, clusters, end);
    return value.substr(byte_begin, byte_end - byte_begin);
}

std::string TextArea::selected_text() const {
    if (!has_selection()) {
        return {};
    }
    const auto range = selection();
    const std::size_t first = *buffer_->find_line(range.first.line_id);
    const std::size_t last = *buffer_->find_line(range.second.line_id);
    std::string out;
    for (std::size_t line = first; line <= last; ++line) {
        if (line != first) {
            out.push_back('\n');
        }
        const std::size_t count =
            text::grapheme_count(buffer_->plain_line(line));
        out += line_slice(line, line == first ? range.first.grapheme : 0,
                          line == last ? range.second.grapheme : count);
    }
    return out;
}

void TextArea::set_text(std::string_view bytes) {
    on_text_will_change();
    try {
        applying_edit_ = true;
        buffer_->set_text(bytes);
        applying_edit_ = false;
    } catch (...) {
        applying_edit_ = false;
        on_text_change_cancelled();
        throw;
    }
    cursor_ = TextLocation{buffer_->line(0).id, 0};
    selection_anchor_.reset();
    top_line_id_ = cursor_.line_id;
    top_wrap_row_ = 0;
    horizontal_scroll_ = 0;
    ensure_cursor_visible();
    on_text_did_change();
}

bool TextArea::editable(std::string& reason) const {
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

bool TextArea::replace_selection(std::string_view replacement) {
    std::string reason;
    if (!editable(reason)) {
        diagnose(std::move(reason));
        return false;
    }
    if (replacement.empty() && !has_selection()) {
        return false;
    }
    const auto range =
        has_selection() ? selection() : std::make_pair(cursor_, cursor_);
    TextBufferPoint result;
    on_text_will_change();
    try {
        applying_edit_ = true;
        result = buffer_->replace(
            TextBufferPoint{range.first.line_id, range.first.grapheme},
            TextBufferPoint{range.second.line_id, range.second.grapheme},
            replacement);
        applying_edit_ = false;
    } catch (const std::exception& error) {
        applying_edit_ = false;
        on_text_change_cancelled();
        diagnose(command_error("edit", error.what()));
        return false;
    }
    cursor_ = TextLocation{result.line_id, result.grapheme};
    selection_anchor_.reset();
    preferred_cell_.reset();
    clamp_cursor();
    ensure_cursor_visible();
    set_interaction("editing", "editing");
    set_interaction("selecting", "idle");
    announce_changed();
    on_text_did_change();
    return true;
}

bool TextArea::insert(std::string inserted) {
    return replace_selection(inserted);
}

bool TextArea::erase_backward() {
    if (has_selection()) {
        return replace_selection("");
    }
    const std::size_t line = *buffer_->find_line(cursor_.line_id);
    if (cursor_.grapheme > 0) {
        selection_anchor_ = TextLocation{cursor_.line_id, cursor_.grapheme - 1};
    } else if (line > 0) {
        selection_anchor_ =
            TextLocation{buffer_->line(line - 1).id,
                         text::grapheme_count(buffer_->plain_line(line - 1))};
    } else {
        return false;
    }
    return replace_selection("");
}

bool TextArea::erase_forward() {
    if (has_selection()) {
        return replace_selection("");
    }
    const std::size_t line = *buffer_->find_line(cursor_.line_id);
    const std::size_t count = text::grapheme_count(buffer_->plain_line(line));
    if (cursor_.grapheme < count) {
        selection_anchor_ = TextLocation{cursor_.line_id, cursor_.grapheme + 1};
    } else if (line + 1 < buffer_->size()) {
        selection_anchor_ = TextLocation{buffer_->line(line + 1).id, 0};
    } else {
        return false;
    }
    return replace_selection("");
}

bool TextArea::move_horizontal(int delta, bool extend) {
    if (delta == 0) {
        return false;
    }
    const std::uint64_t requested =
        delta == std::numeric_limits<int>::min()
            ? static_cast<std::uint64_t>(std::numeric_limits<int>::max()) + 1u
            : static_cast<std::uint64_t>(delta < 0 ? -delta : delta);
    if (requested > kMaxNavigationSteps) {
        return move_document_edge(delta > 0, extend);
    }
    TextLocation location = cursor_;
    bool moved = false;
    for (std::uint64_t step = 0; step < requested; ++step) {
        const std::size_t line = *buffer_->find_line(location.line_id);
        const std::size_t count =
            text::grapheme_count(buffer_->plain_line(line));
        if (delta > 0) {
            if (location.grapheme < count) {
                ++location.grapheme;
            } else if (line + 1 < buffer_->size()) {
                location = TextLocation{buffer_->line(line + 1).id, 0};
            } else {
                break;
            }
        } else if (location.grapheme > 0) {
            --location.grapheme;
        } else if (line > 0) {
            location = TextLocation{
                buffer_->line(line - 1).id,
                text::grapheme_count(buffer_->plain_line(line - 1))};
        } else {
            break;
        }
        moved = true;
    }
    if (moved) {
        set_cursor(location, extend);
    }
    return moved;
}

bool TextArea::move_vertical(int delta, bool extend) {
    if (delta == 0) {
        return false;
    }
    const std::uint64_t requested =
        delta == std::numeric_limits<int>::min()
            ? static_cast<std::uint64_t>(std::numeric_limits<int>::max()) + 1u
            : static_cast<std::uint64_t>(delta < 0 ? -delta : delta);
    if (requested > kMaxNavigationSteps) {
        return move_document_edge(delta > 0, extend);
    }
    prepare_wrap_cache();
    const std::uint32_t target =
        preferred_cell_.has_value() ? *preferred_cell_ : cursor_row_cell();
    Anchor row = cursor_anchor();
    bool moved = false;
    for (std::uint64_t step = 0; step < requested; ++step) {
        if (!step_anchor(row, delta > 0 ? 1 : -1)) {
            break;
        }
        moved = true;
    }
    if (moved) {
        set_cursor(location_on_row(row, target), extend);
        preferred_cell_ = target;
    }
    return moved;
}

bool TextArea::move_page(int pages, bool extend) {
    const std::int64_t rows =
        static_cast<std::int64_t>(pages) *
        std::max<std::int64_t>(1, content_rect().size.height - 1);
    return move_vertical(static_cast<int>(std::clamp<std::int64_t>(
                             rows, std::numeric_limits<int>::min(),
                             std::numeric_limits<int>::max())),
                         extend);
}

bool TextArea::move_line_edge(bool end, bool extend) {
    const std::size_t line = *buffer_->find_line(cursor_.line_id);
    set_cursor(
        TextLocation{cursor_.line_id,
                     end ? text::grapheme_count(buffer_->plain_line(line)) : 0},
        extend);
    return true;
}

bool TextArea::move_document_edge(bool end, bool extend) {
    const std::size_t line = end ? buffer_->size() - 1 : 0;
    set_cursor(
        TextLocation{buffer_->line(line).id,
                     end ? text::grapheme_count(buffer_->plain_line(line)) : 0},
        extend);
    return true;
}

bool TextArea::copy_selection() {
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

bool TextArea::cut_selection() {
    std::string reason;
    if (!editable(reason)) {
        diagnose(std::move(reason));
        return false;
    }
    if (!copy_selection()) {
        return false;
    }
    return replace_selection("");
}

bool TextArea::paste_clipboard() {
    if (clipboard_ == nullptr) {
        diagnose(command_error("paste", "clipboard is unavailable"));
        return false;
    }
    std::optional<std::string> text_value = clipboard_->read();
    if (!text_value.has_value()) {
        diagnose(command_error("paste", "clipboard read failed"));
        return false;
    }
    const std::size_t source_bytes = text_value->size();
    return paste_text(std::move(*text_value), false, false, source_bytes);
}

bool TextArea::paste_text(std::string text_value, bool, bool, std::size_t) {
    return insert(std::move(text_value));
}

nlohmann::json TextArea::capture_persistence_field(std::string_view key) const {
    if (key == "scroll_anchor") {
        return {{"line_id", top_line_id_}, {"wrap_row", top_wrap_row_}};
    }
    return Widget::capture_persistence_field(key);
}

void TextArea::restore_persistence_field(std::string_view key,
                                         const nlohmann::json& value) {
    if (key == "scroll_anchor") {
        if (!value.is_object() || !value.contains("line_id") ||
            !value.contains("wrap_row") ||
            !value["line_id"].is_number_integer() ||
            !value["wrap_row"].is_number_integer() ||
            value["line_id"].get<std::int64_t>() < 0 ||
            value["wrap_row"].get<std::int64_t>() < 0) {
            throw WidgetError("text-area.persistence: invalid scroll anchor");
        }
        const Anchor anchor =
            normalized_anchor({value["line_id"].get<std::uint64_t>(),
                               value["wrap_row"].get<std::size_t>()});
        top_line_id_ = anchor.line_id;
        top_wrap_row_ = anchor.wrap_row;
        mark_invalidated(InvalidationClass::Paint);
        return;
    }
    Widget::restore_persistence_field(key, value);
}

bool TextArea::scroll_rows(std::int64_t delta) {
    if (delta == 0) {
        return false;
    }
    const std::uint64_t requested =
        delta == std::numeric_limits<std::int64_t>::min()
            ? static_cast<std::uint64_t>(
                  std::numeric_limits<std::int64_t>::max()) +
                  1u
            : static_cast<std::uint64_t>(delta < 0 ? -delta : delta);
    if (requested > kMaxNavigationSteps) {
        return scroll_document(delta > 0);
    }
    Anchor anchor{top_line_id_, top_wrap_row_};
    bool moved = false;
    for (std::uint64_t step = 0; step < requested; ++step) {
        if (!step_anchor(anchor, delta > 0 ? 1 : -1)) {
            break;
        }
        moved = true;
    }
    if (moved) {
        top_line_id_ = anchor.line_id;
        top_wrap_row_ = anchor.wrap_row;
        mark_invalidated(InvalidationClass::Paint);
    }
    return moved;
}

bool TextArea::scroll_pages(std::int64_t pages) {
    const std::int64_t page =
        std::max<std::int64_t>(1, content_rect().size.height - 1);
    if ((pages > 0 &&
         pages > std::numeric_limits<std::int64_t>::max() / page) ||
        (pages < 0 &&
         pages < std::numeric_limits<std::int64_t>::min() / page)) {
        return scroll_document(pages > 0);
    }
    return scroll_rows(pages * page);
}

bool TextArea::scroll_document(bool end) {
    Anchor anchor{buffer_->line(0).id, 0};
    if (end) {
        const std::size_t last = buffer_->size() - 1;
        const auto& rows =
            wrap_cache_.rows(buffer_->line(last), buffer_->plain_line(last));
        anchor =
            Anchor{buffer_->line(last).id, rows.empty() ? 0 : rows.size() - 1};
        for (std::int32_t i = 1; i < content_rect().size.height; ++i) {
            if (!step_anchor(anchor, -1)) {
                break;
            }
        }
    }
    const bool moved =
        anchor.line_id != top_line_id_ || anchor.wrap_row != top_wrap_row_;
    top_line_id_ = anchor.line_id;
    top_wrap_row_ = anchor.wrap_row;
    if (moved) {
        mark_invalidated(InvalidationClass::Paint);
    }
    return moved;
}

bool TextArea::scroll_horizontal(std::int64_t cells) {
    if (wrap_value_ != TextWrap::None || cells == 0) {
        return false;
    }
    const std::uint32_t current = horizontal_scroll_;
    std::uint32_t next = current;
    if (cells > 0) {
        next = static_cast<std::uint32_t>(
            std::min<std::uint64_t>(std::numeric_limits<std::uint32_t>::max(),
                                    static_cast<std::uint64_t>(current) +
                                        static_cast<std::uint64_t>(cells)));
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

void TextArea::scroll_to_line(std::uint64_t line, std::uint32_t column) {
    const std::size_t selected = static_cast<std::size_t>(
        std::min<std::uint64_t>(
            line, static_cast<std::uint64_t>(buffer_->size() - 1)));
    top_line_id_ = buffer_->line(selected).id;
    top_wrap_row_ = 0;
    scroll_horizontal(static_cast<std::int64_t>(column) - horizontal_scroll_);
    if (wrap_value_ != TextWrap::None) {
        horizontal_scroll_ = 0;
    }
    mark_invalidated(InvalidationClass::Paint);
}

bool TextArea::scroll_to_anchor(const nlohmann::json& anchor,
                                std::uint32_t column) {
    if (!anchor.is_object() || anchor.size() != 2 ||
        !anchor.contains("lineId") || !anchor.contains("wrapRow")) {
        return false;
    }
    const auto line_id = bounded_unsigned(
        anchor.at("lineId"), std::numeric_limits<std::uint64_t>::max());
    const auto wrap_row = bounded_unsigned(
        anchor.at("wrapRow"), std::numeric_limits<std::uint64_t>::max());
    if (!line_id.has_value() || !wrap_row.has_value() ||
        !buffer_->find_line(*line_id).has_value() ||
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
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

std::uint64_t TextArea::scroll_line() const {
    return static_cast<std::uint64_t>(
        buffer_->find_line(top_line_id_).value_or(0));
}

nlohmann::json TextArea::scroll_anchor() const {
    return {{"lineId", top_line_id_}, {"wrapRow", top_wrap_row_}};
}

void TextArea::announce_changed() {
    if (mounted()) {
        emit_event(
            "text.changed",
            {{"value", buffer_->text()},
             {"cursor",
              {{"line_id", cursor_.line_id}, {"grapheme", cursor_.grapheme}}},
             {"dropped_lines", buffer_->dropped_lines()},
             {"truncated_lines", buffer_->truncated_lines()}});
    }
}

void TextArea::note_buffer_change(const TextBufferChange& change) {
    if (change.kind == TextBufferChangeKind::Reset) {
        wrap_cache_.clear();
        top_line_id_ = buffer_->line(0).id;
        top_wrap_row_ = 0;
    } else if (change.kind == TextBufferChangeKind::LineMutated ||
               change.kind == TextBufferChangeKind::LineErased) {
        wrap_cache_.invalidate_line(change.line_id);
    }
    search_revision_ = std::numeric_limits<std::uint64_t>::max();
    if (!applying_edit_) {
        clamp_cursor();
        const Anchor anchor = normalized_anchor({top_line_id_, top_wrap_row_});
        top_line_id_ = anchor.line_id;
        top_wrap_row_ = anchor.wrap_row;
        ensure_cursor_visible();
    }
    mark_invalidated(InvalidationClass::Measure);
}

void TextArea::rebuild_search() const {
    search_matches_.clear();
    search_truncated_ = false;
    if (!search_query_.empty()) {
        for (std::size_t line = 0; line < buffer_->size(); ++line) {
            const std::string value = buffer_->plain_line(line);
            const auto clusters = text::grapheme_clusters(value);
            const std::size_t remaining = kMaxMatches - search_matches_.size();
            const auto occurrences = find_occurrences(
                value, search_query_, search_case_sensitive_, remaining);
            for (const auto& occurrence : occurrences) {
                search_matches_.push_back(TextSearchMatch{
                    buffer_->line(line).id,
                    grapheme_at_byte(clusters, occurrence.first),
                    grapheme_at_byte(clusters, occurrence.second)});
            }
            if (search_matches_.size() == kMaxMatches) {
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

void TextArea::ensure_search_current() const {
    if (search_revision_ != buffer_->revision()) {
        rebuild_search();
    }
}

std::size_t TextArea::search_match_count() const {
    ensure_search_current();
    return search_matches_.size();
}

bool TextArea::jump_to_match(std::size_t index) {
    ensure_search_current();
    if (index >= search_matches_.size()) {
        return false;
    }
    current_match_ = index;
    const TextSearchMatch& match = search_matches_[index];
    if (!buffer_->find_line(match.line_id).has_value()) {
        rebuild_search();
        return false;
    }
    selection_anchor_ = TextLocation{match.line_id, match.grapheme_start};
    cursor_ = TextLocation{match.line_id, match.grapheme_end};
    preferred_cell_.reset();
    ensure_cursor_visible();
    set_interaction("selecting", "selecting");
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

void TextArea::announce_search() {
    if (mounted()) {
        emit_event("view.searched",
                   {{"query", search_query_},
                    {"match_count", search_matches_.size()},
                    {"current", current_match_.has_value()
                                    ? nlohmann::json(*current_match_ + 1)
                                    : nlohmann::json(nullptr)},
                    {"truncated", search_truncated_}});
    }
}

bool TextArea::search(std::string query, bool case_sensitive) {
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

bool TextArea::search_next() {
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

bool TextArea::search_previous() {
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

void TextArea::paint_row(Painter& painter, const VisibleRow& row,
                         std::int32_t y) const {
    const TextLine& source = buffer_->line(row.line_index);
    const std::string value = buffer_->plain_line(row.line_index);
    const std::string_view value_view(value);
    const auto clusters = text::grapheme_clusters(value);
    const Style base = resolved_style();
    std::vector<Style> styles(clusters.size(), base);

    for (const TextHighlightRule& rule : highlights_) {
        Style rule_style = resolved_part_style("highlight-" + rule.name);
        rule_style.attrs = rule_style.attrs.with(Attr::Underline);
        const auto occurrences = find_occurrences(
            value, rule.needle, rule.case_sensitive, kDefaultTextLineBytes + 1);
        for (const auto& occurrence : occurrences) {
            const std::size_t begin =
                grapheme_at_byte(clusters, occurrence.first);
            const std::size_t end =
                grapheme_at_byte(clusters, occurrence.second);
            for (std::size_t index = begin;
                 index < end && index < styles.size(); ++index) {
                styles[index] = styles[index].merge(rule_style);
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
        for (std::size_t index = match.grapheme_start;
             index < match.grapheme_end && index < styles.size(); ++index) {
            styles[index] = styles[index].merge(effective);
        }
    }
    if (has_selection()) {
        const auto range = selection();
        const std::size_t first = *buffer_->find_line(range.first.line_id);
        const std::size_t last = *buffer_->find_line(range.second.line_id);
        if (row.line_index >= first && row.line_index <= last) {
            const std::size_t begin =
                row.line_index == first ? range.first.grapheme : 0;
            const std::size_t end = row.line_index == last
                                        ? range.second.grapheme
                                        : clusters.size();
            Style selection_style = resolved_part_style("selection");
            selection_style.attrs = selection_style.attrs.with(Attr::Reverse);
            for (std::size_t index = begin;
                 index < end && index < styles.size(); ++index) {
                styles[index] = styles[index].merge(selection_style);
            }
        }
    }

    const Style marked = extra_marked_style();
    for (std::size_t index = row.row.grapheme_start;
         index < row.row.grapheme_end && index < styles.size(); ++index) {
        if (extra_marked_location(source.id, index)) {
            styles[index] = styles[index].merge(marked);
        }
    }

    if (line_numbers_.get() && row.wrap_index == 0) {
        const std::string number = std::to_string(row.line_index + 1);
        const std::int32_t gutter = static_cast<std::int32_t>(gutter_width());
        const Point origin{
            content_rect().origin.x +
                std::max<std::int32_t>(
                    0, gutter - 1 - static_cast<std::int32_t>(number.size())),
            y};
        Style line_style = resolved_part_style("line-number");
        line_style.attrs = line_style.attrs.with(Attr::Dim);
        painter.write_text(origin, number, line_style);
    }

    const std::int32_t x = row_text_x(row);
    std::uint32_t row_cell = 0;
    const std::uint32_t skip =
        wrap_value_ == TextWrap::None ? horizontal_scroll_ : 0;
    for (std::size_t index = row.row.grapheme_start;
         index < row.row.grapheme_end && index < clusters.size(); ++index) {
        const std::string_view cluster = value_view.substr(
            clusters[index].byte_offset, clusters[index].byte_length);
        const std::uint32_t width =
            std::max<std::uint32_t>(1, text::grapheme_width(cluster));
        if (row_cell + width <= skip || row_cell < skip) {
            row_cell += width;
            continue;
        }
        const std::int32_t draw_x =
            x + static_cast<std::int32_t>(row_cell - skip);
        if (draw_x + static_cast<std::int32_t>(width) >
            content_rect().right()) {
            break;
        }
        painter.write_text(Point{draw_x, y}, cluster, styles[index]);
        row_cell += width;
    }
}

void TextArea::on_paint(Painter& painter) const {
    const Rect content = content_rect();
    if (content.empty()) {
        return;
    }
    painter.fill(content, resolved_style());
    const auto rows = visible_rows();
    for (std::size_t index = 0; index < rows.size(); ++index) {
        paint_row(painter, rows[index],
                  content.origin.y + static_cast<std::int32_t>(index));
    }
}

std::optional<Cursor> TextArea::on_cursor_request() const {
    if (enablement() == Enablement::DISABLED ||
        availability() != Availability::AVAILABLE || content_rect().empty()) {
        return std::nullopt;
    }
    const Anchor cursor_row = cursor_anchor();
    const auto rows = visible_rows();
    for (std::size_t index = 0; index < rows.size(); ++index) {
        if (buffer_->line(rows[index].line_index).id != cursor_row.line_id ||
            rows[index].wrap_index != cursor_row.wrap_row) {
            continue;
        }
        const std::uint32_t cell = cursor_row_cell();
        const std::uint32_t skip =
            wrap_value_ == TextWrap::None ? horizontal_scroll_ : 0;
        if (cell < skip || cell - skip > text_width()) {
            return std::nullopt;
        }
        const std::int32_t x = std::min(
            content_rect().right() - 1,
            row_text_x(rows[index]) + static_cast<std::int32_t>(cell - skip));
        return Cursor{Point{x, content_rect().origin.y +
                                   static_cast<std::int32_t>(index)},
                      CursorShape::Bar, true, false};
    }
    return std::nullopt;
}

Size TextArea::on_measure(layout::LayoutContext&, Size available) {
    return available;
}

void TextArea::on_arrange(layout::LayoutContext&, Rect) {
    prepare_wrap_cache();
    ensure_cursor_visible();
}

std::vector<std::string> TextArea::style_parts() const {
    std::vector<std::string> parts{"line-number", "match", "selection",
                                   "cursor"};
    for (const TextHighlightRule& rule : highlights_) {
        parts.push_back("highlight-" + rule.name);
    }
    return parts;
}

void TextArea::diagnose(std::string message) const {
    if (tree() != nullptr) {
        tree()->diagnose(std::move(message));
    }
}

void TextArea::register_commands() {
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
    ensure("text.move_line", "Move text cursor by visual lines",
           {{"delta", commands::ArgKind::Integer, true},
            {"extend", commands::ArgKind::Boolean, false}});
    ensure("text.move_page", "Move text cursor by pages",
           {{"delta", commands::ArgKind::Integer, true},
            {"extend", commands::ArgKind::Boolean, false}});
    ensure("text.move_boundary", "Move text cursor to a boundary",
           {{"scope", commands::ArgKind::String, true},
            {"edge", commands::ArgKind::String, true},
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
    ensure("model.export", "Export model content", model_export_command_schema());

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
                        "text area was destroyed");
                }
                return handler(context);
            }));
    };
    const auto edit_enabled = [this](const commands::CommandContext&) {
        std::string reason;
        return editable(reason);
    };
    add(
        "text.insert",
        [this](const commands::CommandContext& context) {
            return insert(context.args.value("text", ""))
                       ? commands::CommandResult::completed()
                       : commands::CommandResult::failed(
                             command_error("insert", "edit rejected"));
        },
        edit_enabled);
    add(
        "text.delete",
        [this](const commands::CommandContext& context) {
            const std::string direction =
                context.args.value("direction", "backward");
            if (direction != "backward" && direction != "forward") {
                return commands::CommandResult::failed(command_error(
                    "delete", "direction must be backward or forward"));
            }
            const bool changed =
                direction == "forward" ? erase_forward() : erase_backward();
            return changed ? commands::CommandResult::completed()
                           : commands::CommandResult::failed(
                                 command_error("delete", "nothing deleted"));
        },
        edit_enabled);
    add("text.move_cursor", [this](const commands::CommandContext& context) {
        const std::int64_t requested =
            context.args.value<std::int64_t>("delta", 0);
        move_horizontal(static_cast<int>(std::clamp<std::int64_t>(
                            requested, std::numeric_limits<int>::min(),
                            std::numeric_limits<int>::max())),
                        context.args.value("extend", false));
        return commands::CommandResult::completed();
    });
    add("text.move_line", [this](const commands::CommandContext& context) {
        const std::int64_t requested =
            context.args.value<std::int64_t>("delta", 0);
        move_vertical(static_cast<int>(std::clamp<std::int64_t>(
                          requested, std::numeric_limits<int>::min(),
                          std::numeric_limits<int>::max())),
                      context.args.value("extend", false));
        return commands::CommandResult::completed();
    });
    add("text.move_page", [this](const commands::CommandContext& context) {
        const std::int64_t requested =
            context.args.value<std::int64_t>("delta", 0);
        move_page(static_cast<int>(std::clamp<std::int64_t>(
                      requested, std::numeric_limits<int>::min(),
                      std::numeric_limits<int>::max())),
                  context.args.value("extend", false));
        return commands::CommandResult::completed();
    });
    add("text.move_boundary", [this](const commands::CommandContext& context) {
        const std::string scope = context.args.value("scope", "");
        const std::string edge = context.args.value("edge", "");
        if ((scope != "line" && scope != "document") ||
            (edge != "start" && edge != "end")) {
            return commands::CommandResult::failed(
                command_error("move_boundary", "invalid scope or edge"));
        }
        const bool extend = context.args.value("extend", false);
        if (scope == "line") {
            move_line_edge(edge == "end", extend);
        } else {
            move_document_edge(edge == "end", extend);
        }
        return commands::CommandResult::completed();
    });
    add("text.select", [this](const commands::CommandContext& context) {
        const std::string mode = context.args.value("mode", "");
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
        [this](const commands::CommandContext&) {
            return copy_selection() ? commands::CommandResult::completed()
                                    : commands::CommandResult::failed(
                                          command_error("copy", "copy failed"));
        },
        [this](const commands::CommandContext&) {
            return has_selection() && clipboard_ != nullptr;
        });
    add(
        "text.cut",
        [this](const commands::CommandContext&) {
            return cut_selection() ? commands::CommandResult::completed()
                                   : commands::CommandResult::failed(
                                         command_error("cut", "cut failed"));
        },
        [this, edit_enabled](const commands::CommandContext& context) {
            return edit_enabled(context) && has_selection() &&
                   clipboard_ != nullptr;
        });
    add(
        "text.paste",
        [this](const commands::CommandContext& context) {
            const bool changed =
                context.args.contains("text")
                    ? paste_text(
                          context.args.at("text").get<std::string>(),
                          context.args.value("bracketed", false),
                          context.args.value("truncated", false),
                          static_cast<std::size_t>(std::max<std::int64_t>(
                              0, context.args.value<std::int64_t>("size", 0))))
                    : paste_clipboard();
            return changed ? commands::CommandResult::completed()
                           : commands::CommandResult::failed(
                                 command_error("paste", "paste failed"));
        },
        [this, edit_enabled](const commands::CommandContext& context) {
            return edit_enabled(context) &&
                   (context.args.contains("text") || clipboard_ != nullptr);
        });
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
                    "scroll_to", "anchor is unavailable for this text area"));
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
    add(
        "model.export",
        [this](const commands::CommandContext& context) {
            return export_controller_.start(
                context, address(), [this](persistence::ExportScope) {
                    persistence::ExportDataset dataset;
                    dataset.records.push_back(buffer_->text());
                    dataset.validate();
                    return dataset;
                });
        },
        [this](const commands::CommandContext&) {
            return export_controller_.available();
        });
}

void TextArea::register_input_handlers() {
    if (router_ == nullptr) {
        return;
    }
    std::weak_ptr<int> guard = alive_;
    router_handlers_.push_back(router_->add_handler(
        *this, "input.text", [guard](events::EventContext& context) {
            if (!guard.expired()) {
                context.dispatch_command(
                    "text.insert",
                    {{"text", context.event().payload.value("text", "")}});
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.paste", [guard](events::EventContext& context) {
            if (!guard.expired()) {
                context.dispatch_command(
                    "text.paste",
                    {{"text", context.event().payload.value("text", "")},
                     {"bracketed", true},
                     {"truncated",
                      context.event().payload.value("truncated", false)},
                     {"size",
                      context.event().payload.value<std::int64_t>("size", 0)}});
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.key.pressed",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            if (!use_direct_key_handler()) {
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
            } else if (key == "Up" || key == "Shift+Up") {
                context.dispatch_command(
                    "text.move_line",
                    {{"delta", -1}, {"extend", key == "Shift+Up"}});
            } else if (key == "Down" || key == "Shift+Down") {
                context.dispatch_command(
                    "text.move_line",
                    {{"delta", 1}, {"extend", key == "Shift+Down"}});
            } else if (key == "PageUp" || key == "Shift+PageUp") {
                context.dispatch_command(
                    "text.move_page",
                    {{"delta", -1}, {"extend", key == "Shift+PageUp"}});
            } else if (key == "PageDown" || key == "Shift+PageDown") {
                context.dispatch_command(
                    "text.move_page",
                    {{"delta", 1}, {"extend", key == "Shift+PageDown"}});
            } else if (key == "Home" || key == "Shift+Home") {
                context.dispatch_command("text.move_boundary",
                                         {{"scope", "line"},
                                          {"edge", "start"},
                                          {"extend", key == "Shift+Home"}});
            } else if (key == "End" || key == "Shift+End") {
                context.dispatch_command("text.move_boundary",
                                         {{"scope", "line"},
                                          {"edge", "end"},
                                          {"extend", key == "Shift+End"}});
            } else if (key == "Ctrl+Home" || key == "Ctrl+Shift+Home") {
                context.dispatch_command(
                    "text.move_boundary",
                    {{"scope", "document"},
                     {"edge", "start"},
                     {"extend", key == "Ctrl+Shift+Home"}});
            } else if (key == "Ctrl+End" || key == "Ctrl+Shift+End") {
                context.dispatch_command("text.move_boundary",
                                         {{"scope", "document"},
                                          {"edge", "end"},
                                          {"extend", key == "Ctrl+Shift+End"}});
            } else if (key == "Backspace") {
                context.dispatch_command("text.delete",
                                         {{"direction", "backward"}});
            } else if (key == "Delete") {
                context.dispatch_command("text.delete",
                                         {{"direction", "forward"}});
            } else if (key == "Enter") {
                context.dispatch_command("text.insert", {{"text", "\n"}});
            } else if (key == "Ctrl+A") {
                context.dispatch_command("text.select", {{"mode", "all"}});
            } else if (key == "Ctrl+C") {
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
            } else if (key == "F3") {
                context.dispatch_command("view.search_next");
            } else if (key == "Shift+F3") {
                context.dispatch_command("view.search_prev");
            } else if (key == "Ctrl+W") {
                context.dispatch_command("view.toggle_wrap");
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
            if (guard.expired()) {
                return;
            }
            const auto location =
                location_at(Point{context.event().payload.value("x", 0),
                                  context.event().payload.value("y", 0)});
            if (location.has_value()) {
                set_cursor(*location, false);
                selection_anchor_ = cursor_;
                pointer_selecting_ = selectable_.get();
                set_interaction("editing", "editing");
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
                set_cursor(*location, true);
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(
        router_->add_handler(*this, "input.mouse.released",
                             [this, guard](events::EventContext& context) {
                                 if (!guard.expired() && pointer_selecting_) {
                                     pointer_selecting_ = false;
                                     if (!has_selection()) {
                                         selection_anchor_.reset();
                                         set_interaction("selecting", "idle");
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

void TextArea::on_mount() {
    commands_ = tree() != nullptr ? tree()->command_registry() : nullptr;
    router_ = tree() != nullptr ? tree()->router() : nullptr;
    clipboard_ = tree() != nullptr ? tree()->clipboard_service() : nullptr;
    if (tree() != nullptr && commands_ != nullptr &&
        tree()->export_service() != nullptr &&
        tree()->operator_audit_log() != nullptr) {
        export_controller_.attach(
            tree()->queue(), *commands_, *tree()->export_service(),
            *tree()->operator_audit_log(), tree()->scheduler(), widget_scope(),
            "text-area");
    }
    register_commands();
    register_input_handlers();
}

void TextArea::on_unmount() { detach_runtime_services(); }

void TextArea::detach_runtime_services() {
    export_controller_.detach("text area was unmounted");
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

nlohmann::json TextArea::inspect() const {
    ensure_search_current();
    nlohmann::json out = Widget::inspect();
    const auto range = selection();
    out["accessibility"] = {
        {"role", "textbox"},
        {"multiline", true},
        {"read_only", false},
        {"value", buffer_->text()},
        {"description",
         search_query_.empty()
             ? nlohmann::json(nullptr)
             : nlohmann::json(std::to_string(search_matches_.size()) +
                              " matches for " + search_query_)},
    };
    out["text_area"] = {
        {"wrap", wrap_.get()},
        {"align", align_.get()},
        {"line_numbers", line_numbers_.get()},
        {"selectable", selectable_.get()},
        {"line_count", buffer_->size()},
        {"buffer_revision", buffer_->revision()},
        {"dropped_lines", buffer_->dropped_lines()},
        {"truncated_lines", buffer_->truncated_lines()},
        {"replacement_codepoints", buffer_->replacement_codepoints()},
        {"nul_codepoints", buffer_->nul_codepoints()},
        {"cursor",
         {{"line_id", cursor_.line_id}, {"grapheme", cursor_.grapheme}}},
        {"selection_start",
         {{"line_id", range.first.line_id},
          {"grapheme", range.first.grapheme}}},
        {"selection_end",
         {{"line_id", range.second.line_id},
          {"grapheme", range.second.grapheme}}},
        {"scroll_anchor",
         {{"line_id", top_line_id_}, {"wrap_row", top_wrap_row_}}},
        {"horizontal_scroll", horizontal_scroll_},
        {"search_query", search_query_},
        {"search_match_count", search_matches_.size()},
        {"search_current", current_match_.has_value()
                               ? nlohmann::json(*current_match_ + 1)
                               : nlohmann::json(nullptr)},
        {"search_truncated", search_truncated_},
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
