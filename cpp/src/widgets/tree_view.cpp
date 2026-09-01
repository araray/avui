// TreeView implementation — file 05 §6.3.1 (AVUI-WID-022).
#include <avui/widgets/tree_view.hpp>

#include <algorithm>
#include <iterator>
#include <limits>
#include <utility>

#include <avui/style/engine.hpp>
#include <avui/text/grapheme.hpp>
#include <avui/text/sanitize.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {
namespace {

constexpr std::size_t kMaxLabelBytes = 64 * 1024;
constexpr std::size_t kMaxBranchMessageBytes = 512;

std::string safe_line(std::string_view value, std::size_t max_bytes) {
    std::string out = text::sanitize(value);
    std::replace(out.begin(), out.end(), '\n', ' ');
    if (out.size() <= max_bytes) {
        return out;
    }
    std::size_t end = 0;
    for (const auto& cluster : text::grapheme_clusters(out)) {
        const std::size_t next = cluster.byte_offset + cluster.byte_length;
        if (next > max_bytes) {
            break;
        }
        end = next;
    }
    out.resize(end);
    return out;
}

const char* branch_state_name(TreeBranchState state) noexcept {
    switch (state) {
    case TreeBranchState::Ready:
        return "ready";
    case TreeBranchState::Loading:
        return "loading";
    case TreeBranchState::Error:
        return "error";
    }
    return "ready";
}

struct TreeGlyphs {
    std::string branch;
    std::string last_branch;
    std::string horizontal;
    std::string collapsed;
    std::string expanded;
};

TreeGlyphs glyphs_for(style::GlyphSetKind kind) {
    switch (kind) {
    case style::GlyphSetKind::Ascii:
        return {"|", "+", "-", "+", "-"};
    case style::GlyphSetKind::Heavy:
        return {u8"┣", u8"┗", u8"━", u8"▸", u8"▾"};
    case style::GlyphSetKind::Double:
        return {u8"╠", u8"╚", u8"═", u8"▸", u8"▾"};
    case style::GlyphSetKind::Dashed:
        return {u8"├", u8"└", u8"╌", u8"▸", u8"▾"};
    case style::GlyphSetKind::Light:
    case style::GlyphSetKind::Rounded:
        return {u8"├", u8"└", u8"─", u8"▸", u8"▾"};
    }
    return {"|", "+", "-", "+", "-"};
}

style::GlyphSetKind selected_glyph_kind(const TreeView& widget) {
    const std::string& requested = widget.connectors();
    const style::StyleEngine* engine =
        widget.tree() != nullptr ? widget.tree()->style_engine() : nullptr;
    if (requested == "auto") {
        return engine != nullptr ? engine->glyphs().kind
                                 : style::GlyphSetKind::Ascii;
    }
    const auto kind = style::glyph_set_kind_from_name(requested);
    if (!kind.has_value()) {
        return style::GlyphSetKind::Ascii;
    }
    if (engine == nullptr) {
        // No capability profile means no evidence of UTF-8 support.
        return style::GlyphSetKind::Ascii;
    }
    return style::select_glyph_set(engine->theme().glyph_sets, *kind,
                                   engine->capabilities())
        .kind;
}

std::string command_error(std::string_view action, std::string_view detail) {
    return "tree-view." + std::string(action) + ": " + std::string(detail);
}

} // namespace

WidgetConfig TreeView::tree_config(WidgetConfig config) {
    if (config.type_name == "Widget") {
        config.type_name = "TreeView";
    }
    if (config.style_role.empty()) {
        config.style_role = "tree";
    }
    config.focusable = true;
    return config;
}

TreeView::TreeView(WidgetConfig config) : TreeView(std::move(config), "id") {}

TreeView::TreeView(WidgetConfig config, std::string node_key)
    : TreeView(config,
               std::make_shared<data::TreeModel>(
                   (config.id.empty() ? "tree-view" : config.id) + ".model",
                   std::move(node_key))) {}

TreeView::TreeView(WidgetConfig config,
                   std::shared_ptr<data::TreeModel> owned_model)
    : TreeView(std::move(config), *owned_model) {
    owned_model_ = std::move(owned_model);
}

TreeView::TreeView(WidgetConfig config, data::TreeModel& model)
    : DataWidget(tree_config(std::move(config))), model_(model),
      lazy_(&properties(), "lazy",
            [] {
                PropertyDeclaration<bool> declaration;
                declaration.invalidation = InvalidationClass::Semantics;
                declaration.config_eligible = true;
                return declaration;
            }()),
      indent_(
          &properties(), "indent",
          [] {
              PropertyDeclaration<std::int64_t> declaration;
              declaration.initial = 2;
              declaration.invalidation = InvalidationClass::Measure;
              declaration.normalize = [](std::int64_t value) {
                  if (value < 1 || value > 16) {
                      throw PropertyError(
                          "tree-view.indent: expected an integer in [1, 16]");
                  }
                  return value;
              };
              declaration.config_eligible = true;
              return declaration;
          }()),
      connectors_(&properties(), "connectors", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.initial = "auto";
          declaration.invalidation = InvalidationClass::Paint;
          declaration.normalize = [](const std::string& value) {
              if (value != "auto" &&
                  !style::glyph_set_kind_from_name(value).has_value()) {
                  throw PropertyError(
                      "tree-view.connectors: expected auto, ascii, light, "
                      "heavy, double, rounded, or dashed");
              }
              return value;
          };
          declaration.config_eligible = true;
          return declaration;
      }()) {
    declare_interaction_dimension("cursor", {"none", "present"}, "none");
    declare_interaction_dimension("selected", {"none", "some"}, "none");
    declare_interaction_dimension("expanded", {"none", "some"}, "none");
    declare_persistence_field(PersistenceField{"expanded_keys",
                                               "array",
                                               nlohmann::json::array(),
                                               Sensitivity::Public,
                                               {}});
    declare_persistence_field(PersistenceField{"selection_keys",
                                               "array",
                                               nlohmann::json::array(),
                                               Sensitivity::Public,
                                               {}});

    lazy_.add_observer([this](const bool&, const bool& value) {
        if (!value) {
            branch_status_.clear();
            loaded_.clear();
            for (auto it = expanded_.begin(); it != expanded_.end();) {
                it = model_.children_of(*it).empty() ? expanded_.erase(it)
                                                     : std::next(it);
            }
        }
        rebuild_projection();
    });
    indent_.add_observer([this](const std::int64_t&, const std::int64_t&) {
        mark_invalidated(InvalidationClass::Measure);
    });
    model_subscription_ = model_.subscribe(
        [this](data::Model& changed) { note_model_change(changed); });
    rebuild_projection();
}

TreeView::~TreeView() {
    detach_runtime_services();
    if (model_subscription_ != 0) {
        model_.unsubscribe(model_subscription_);
    }
}

nlohmann::json TreeView::key_at(RowIndex row) const {
    return projection_.at(row).key;
}

std::optional<RowIndex>
TreeView::find_visible_key(const nlohmann::json& key) const {
    const auto found = positions_.find(key);
    return found == positions_.end() ? std::nullopt
                                     : std::optional<RowIndex>(found->second);
}

std::string TreeView::label_for(const nlohmann::json& key) const {
    const nlohmann::json* value = model_.get(key);
    if (value == nullptr) {
        return {};
    }
    if (value->is_object()) {
        for (const char* field : {"label", "name"}) {
            const auto found = value->find(field);
            if (found != value->end()) {
                return safe_line(found->is_string() ? found->get<std::string>()
                                                    : found->dump(),
                                 kMaxLabelBytes);
            }
        }
    }
    return safe_line(key.is_string() ? key.get<std::string>() : key.dump(),
                     kMaxLabelBytes);
}

bool TreeView::lazy_candidate(const nlohmann::json& key) const {
    if (!lazy_.get() || loaded_.count(key) != 0 ||
        !model_.children_of(key).empty()) {
        return false;
    }
    const nlohmann::json* value = model_.get(key);
    if (value == nullptr || !value->is_object()) {
        return false;
    }
    const auto hint = value->find("has_children");
    return hint != value->end() && hint->is_boolean() && hint->get<bool>();
}

bool TreeView::expandable(const nlohmann::json& key) const {
    return !model_.children_of(key).empty() || lazy_candidate(key) ||
           branch_status_.count(key) != 0;
}

std::int32_t TreeView::disclosure_x(const VisibleNode& node) const {
    const std::uint64_t x = static_cast<std::uint64_t>(node.depth) *
                            static_cast<std::uint64_t>(indent_.get());
    return x > static_cast<std::uint64_t>(
                   std::numeric_limits<std::int32_t>::max())
               ? std::numeric_limits<std::int32_t>::max()
               : static_cast<std::int32_t>(x);
}

void TreeView::rebuild_projection() {
    struct Pending {
        nlohmann::json key;
        std::uint32_t depth;
        std::uint32_t position;
        std::uint32_t set_size;
        bool last;
    };

    projection_.clear();
    positions_.clear();
    const std::vector<nlohmann::json> roots = model_.roots();
    std::vector<Pending> stack;
    stack.reserve(roots.size());
    for (std::size_t index = roots.size(); index > 0; --index) {
        stack.push_back(Pending{
            roots[index - 1], 0, static_cast<std::uint32_t>(index),
            static_cast<std::uint32_t>(roots.size()), index == roots.size()});
    }
    while (!stack.empty()) {
        Pending pending = std::move(stack.back());
        stack.pop_back();
        const RowIndex row = static_cast<RowIndex>(projection_.size());
        positions_.emplace(pending.key, row);
        projection_.push_back(VisibleNode{std::move(pending.key), pending.depth,
                                          pending.position, pending.set_size,
                                          pending.last});
        const nlohmann::json& key = projection_.back().key;
        if (expanded_.count(key) == 0) {
            continue;
        }
        const std::vector<nlohmann::json> children = model_.children_of(key);
        for (std::size_t index = children.size(); index > 0; --index) {
            stack.push_back(Pending{children[index - 1], pending.depth + 1,
                                    static_cast<std::uint32_t>(index),
                                    static_cast<std::uint32_t>(children.size()),
                                    index == children.size()});
        }
    }
    reconcile_identity();
    if (presentation_state() == PresentationState::Normal ||
        presentation_state() == PresentationState::Empty) {
        set_presentation_state(model_.size() == 0 ? PresentationState::Empty
                                                  : PresentationState::Normal);
    }
    mark_invalidated(InvalidationClass::Measure);
}

void TreeView::reconcile_identity() {
    selection_.prune(
        [this](const nlohmann::json& key) { return model_.contains(key); });
    cursor_.reanchor(
        projection_.size(), [this](RowIndex row) { return key_at(row); },
        [this](const nlohmann::json& key) { return find_visible_key(key); });
    scroll_.reanchor(
        projection_.size(), [this](RowIndex row) { return key_at(row); },
        [this](const nlohmann::json& key) { return find_visible_key(key); });
    set_interaction("cursor", cursor_.key().has_value() ? "present" : "none");
    set_interaction("selected", selection_.empty() ? "none" : "some");
    set_interaction("expanded", expanded_.empty() ? "none" : "some");
    keep_cursor_visible();
}

std::vector<nlohmann::json> TreeView::expanded_keys() const {
    return {expanded_.begin(), expanded_.end()};
}

std::vector<nlohmann::json> TreeView::visible_keys() const {
  std::vector<nlohmann::json> result;
  result.reserve(projection_.size());
  for (const VisibleNode &node : projection_) {
    result.push_back(node.key);
  }
  return result;
}

nlohmann::json TreeView::capture_persistence_field(std::string_view key) const {
    if (key == "expanded_keys") {
        return expanded_keys();
    }
    if (key == "selection_keys") {
        return selection_.keys();
    }
    return DataWidget::capture_persistence_field(key);
}

void TreeView::restore_persistence_field(std::string_view key,
                                         const nlohmann::json& value) {
    if (key != "expanded_keys" && key != "selection_keys") {
        DataWidget::restore_persistence_field(key, value);
        return;
    }
    if (!value.is_array()) {
        throw WidgetError("tree-view.persistence: keys must be an array");
    }
    if (key == "expanded_keys") {
        expanded_.clear();
        for (const auto& restored : value) {
            if (model_.contains(restored) && expandable(restored)) {
                expanded_.insert(restored);
            }
        }
        rebuild_projection();
        return;
    }
    selection_.clear();
    for (const auto& restored : value) {
        if (model_.contains(restored)) {
            selection_.select(restored);
        }
    }
    set_interaction("selected", selection_.empty() ? "none" : "some");
    mark_invalidated(InvalidationClass::Paint);
}

bool TreeView::is_expanded(const nlohmann::json& key) const {
    return expanded_.count(key) != 0;
}

TreeBranchState TreeView::branch_state(const nlohmann::json& key) const {
    const auto found = branch_status_.find(key);
    return found == branch_status_.end() ? TreeBranchState::Ready
                                         : found->second.state;
}

std::string TreeView::branch_error(const nlohmann::json& key) const {
    const auto found = branch_status_.find(key);
    return found == branch_status_.end() ? std::string{}
                                         : found->second.message;
}

VisibleRange TreeView::visible_range() const {
    return compute_visible_range(projection_.size(), scroll_.row(),
                                 content_rect().size.height);
}

bool TreeView::expand(const nlohmann::json& key) {
    if (!model_.contains(key) || !expandable(key)) {
        return false;
    }
    const auto status = branch_status_.find(key);
    const bool retry = expanded_.count(key) != 0 &&
                       status != branch_status_.end() &&
                       status->second.state == TreeBranchState::Error;
    if (expanded_.count(key) != 0 && !retry) {
        return false;
    }
    expanded_.insert(key);
    bool loading = false;
    if (lazy_candidate(key)) {
        branch_status_[key] = {TreeBranchState::Loading, {}};
        loading = true;
    }
    rebuild_projection();
    if (mounted()) {
        const auto row = find_visible_key(key);
        const std::uint32_t level =
            row.has_value() ? projection_[*row].depth + 1 : 1;
        emit_event("tree.node_expanded",
                   {{"key", key}, {"level", level}, {"loading", loading}});
    }
    return true;
}

bool TreeView::collapse(const nlohmann::json& key) {
    if (expanded_.erase(key) == 0) {
        return false;
    }
    const auto before = find_visible_key(key);
    const std::uint32_t level =
        before.has_value() ? projection_[*before].depth + 1 : 1;
    rebuild_projection();
    if (mounted()) {
        emit_event("tree.node_collapsed", {{"key", key}, {"level", level}});
    }
    return true;
}

bool TreeView::toggle(const nlohmann::json& key) {
    return is_expanded(key) ? collapse(key) : expand(key);
}

bool TreeView::expand_cursor() {
    if (!cursor_.key().has_value()) {
        return false;
    }
    if (expand(*cursor_.key())) {
        return true;
    }
    return is_expanded(*cursor_.key()) && move_cursor_child();
}

bool TreeView::collapse_cursor() {
    if (!cursor_.key().has_value()) {
        return false;
    }
    return collapse(*cursor_.key()) || move_cursor_parent();
}

bool TreeView::toggle_cursor() {
    return cursor_.key().has_value() && toggle(*cursor_.key());
}

void TreeView::keep_cursor_visible() {
    if (projection_.empty() || !cursor_.key().has_value()) {
        return;
    }
    const std::int64_t viewport =
        std::max<std::int64_t>(1, content_rect().size.height);
    if (cursor_.row() < scroll_.row()) {
        scroll_.scroll_to(cursor_.row(), projection_.size(),
                          [this](RowIndex row) { return key_at(row); });
    } else if (cursor_.row() >= scroll_.row() + viewport) {
        scroll_.scroll_to(
            static_cast<std::int64_t>(cursor_.row()) - viewport + 1,
            projection_.size(), [this](RowIndex row) { return key_at(row); });
    }
}

bool TreeView::move_cursor(std::int64_t delta) {
    if (projection_.empty() || delta == 0) {
        return false;
    }
    const RowIndex before = cursor_.row();
    cursor_.scroll_by(delta, projection_.size(),
                      [this](RowIndex row) { return key_at(row); });
    keep_cursor_visible();
    mark_invalidated(InvalidationClass::Paint);
    return before != cursor_.row();
}

bool TreeView::move_cursor_page(std::int64_t pages) {
    const std::int64_t page =
        std::max<std::int64_t>(1, content_rect().size.height - 1);
    if ((pages > 0 &&
         pages > std::numeric_limits<std::int64_t>::max() / page) ||
        (pages < 0 &&
         pages < std::numeric_limits<std::int64_t>::min() / page)) {
        return move_cursor_edge(pages > 0);
    }
    return move_cursor(pages * page);
}

bool TreeView::move_cursor_edge(bool end) {
    if (projection_.empty()) {
        return false;
    }
    const RowIndex before = cursor_.row();
    cursor_.scroll_to(
        end ? static_cast<std::int64_t>(projection_.size() - 1) : 0,
        projection_.size(), [this](RowIndex row) { return key_at(row); });
    keep_cursor_visible();
    mark_invalidated(InvalidationClass::Paint);
    return before != cursor_.row();
}

bool TreeView::move_cursor_parent() {
    if (!cursor_.key().has_value()) {
        return false;
    }
    const nlohmann::json* parent = model_.parent_of(*cursor_.key());
    if (parent == nullptr || parent->is_null()) {
        return false;
    }
    const auto row = find_visible_key(*parent);
    if (!row.has_value()) {
        return false;
    }
    cursor_.scroll_to(*row, projection_.size(),
                      [this](RowIndex at) { return key_at(at); });
    keep_cursor_visible();
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

bool TreeView::move_cursor_child() {
    if (!cursor_.key().has_value() || !is_expanded(*cursor_.key())) {
        return false;
    }
    const std::vector<nlohmann::json> children =
        model_.children_of(*cursor_.key());
    if (children.empty()) {
        return false;
    }
    const auto row = find_visible_key(children.front());
    if (!row.has_value()) {
        return false;
    }
    cursor_.scroll_to(*row, projection_.size(),
                      [this](RowIndex at) { return key_at(at); });
    keep_cursor_visible();
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

void TreeView::announce_selection() {
    set_interaction("selected", selection_.empty() ? "none" : "some");
    if (mounted()) {
        emit_event("tree.selection_changed",
                   {{"keys", selection_.keys()}, {"count", selection_.size()}});
    }
    mark_invalidated(InvalidationClass::Semantics);
}

bool TreeView::toggle_selection() {
    if (!cursor_.key().has_value()) {
        return false;
    }
    bool selected = false;
    if (!selection_.toggle(*cursor_.key(), selected)) {
        diagnose(command_error("select", "selection bound reached"));
        return false;
    }
    announce_selection();
    return true;
}

bool TreeView::clear_selection() {
    if (selection_.empty()) {
        return false;
    }
    selection_.clear();
    announce_selection();
    return true;
}

bool TreeView::replace_selection(std::vector<nlohmann::json> keys) {
    if (keys.size() > SelectionSet::kMaxSelections) {
        throw WidgetError("tree-view.selection: selection bound exceeded");
    }
    std::set<nlohmann::json> validated;
    for (const auto& key : keys) {
        if (!model_.contains_key(key)) {
            throw WidgetError("tree-view.selection: key is unavailable");
        }
        if (!validated.insert(key).second) {
            throw WidgetError("tree-view.selection: duplicate key");
        }
    }
    const std::vector<nlohmann::json> next(validated.begin(), validated.end());
    if (selection_.keys() == next) {
        return false;
    }
    selection_.clear();
    for (const auto& key : next) {
        selection_.select(key);
    }
    announce_selection();
    return true;
}

void TreeView::scroll_to(RowIndex row) {
    scroll_.scroll_to(row, projection_.size(),
                      [this](RowIndex at) { return key_at(at); });
    mark_invalidated(InvalidationClass::Paint);
}

bool TreeView::scroll_to_anchor(const nlohmann::json& key) {
    const auto row = find_visible_key(key);
    if (!row.has_value()) {
        return false;
    }
    scroll_to(*row);
    return true;
}

bool TreeView::scroll_rows(std::int64_t delta) {
    if (projection_.empty() || delta == 0) {
        return false;
    }
    const RowIndex before = scroll_.row();
    scroll_.scroll_by(delta, projection_.size(),
                      [this](RowIndex row) { return key_at(row); });
    mark_invalidated(InvalidationClass::Paint);
    return before != scroll_.row();
}

bool TreeView::click_row(RowIndex row, std::int32_t content_x) {
    if (row >= projection_.size()) {
        return false;
    }
    const VisibleNode& node = projection_[row];
    if (content_x == disclosure_x(node) && expandable(node.key)) {
        return toggle(node.key); // disclosure never moves the cursor
    }
    cursor_.scroll_to(row, projection_.size(),
                      [this](RowIndex at) { return key_at(at); });
    keep_cursor_visible();
    const bool unchanged =
        selection_.size() == 1 && selection_.contains(node.key);
    selection_.clear();
    selection_.select(node.key);
    if (!unchanged) {
        announce_selection();
    }
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

bool TreeView::complete_branch_load(const nlohmann::json& parent,
                                    std::vector<nlohmann::json> children,
                                    std::string& error) {
    const auto pending = branch_status_.find(parent);
    if (!model_.contains(parent) || pending == branch_status_.end() ||
        pending->second.state != TreeBranchState::Loading) {
        error = "tree-view.complete_branch_load: branch is not loading";
        return false;
    }
    loaded_.insert(parent);
    branch_status_.erase(parent);
    if (!model_.add_children(parent, std::move(children), error)) {
        loaded_.erase(parent);
        branch_status_[parent] = {TreeBranchState::Loading, {}};
        return false;
    }
    if (model_.children_of(parent).empty()) {
        expanded_.erase(parent);
    }
    rebuild_projection();
    return true;
}

bool TreeView::fail_branch_load(const nlohmann::json& parent,
                                std::string message) {
    const auto pending = branch_status_.find(parent);
    if (!model_.contains(parent) || pending == branch_status_.end() ||
        pending->second.state != TreeBranchState::Loading) {
        return false;
    }
    message = safe_line(message, kMaxBranchMessageBytes);
    expanded_.insert(parent);
    branch_status_[parent] = {TreeBranchState::Error, message};
    rebuild_projection();
    if (mounted()) {
        emit_event(
            "tree.branch_error",
            {{"key", parent},
             {"message", message.empty() ? "branch load failed" : message},
             {"retryable", true}});
    }
    return true;
}

void TreeView::note_model_change(data::Model&) {
    for (auto it = expanded_.begin(); it != expanded_.end();) {
        it = model_.contains(*it) ? std::next(it) : expanded_.erase(it);
    }
    for (auto it = loaded_.begin(); it != loaded_.end();) {
        it = model_.contains(*it) ? std::next(it) : loaded_.erase(it);
    }
    for (auto it = branch_status_.begin(); it != branch_status_.end();) {
        if (!model_.contains(it->first)) {
            it = branch_status_.erase(it);
        } else if (it->second.state == TreeBranchState::Loading &&
                   !model_.children_of(it->first).empty()) {
            loaded_.insert(it->first);
            it = branch_status_.erase(it);
        } else {
            ++it;
        }
    }
    rebuild_projection();
}

void TreeView::paint_content(Painter& painter) const {
    const Rect content = content_rect();
    if (content.empty()) {
        return;
    }
    painter.fill(content, resolved_style());
    const TreeGlyphs glyphs = glyphs_for(selected_glyph_kind(*this));
    const VisibleRange range = visible_range();
    for (RowIndex row = range.first; row < range.end(); ++row) {
        const VisibleNode& node = projection_[row];
        const std::int32_t y =
            content.origin.y + static_cast<std::int32_t>(row - range.first);
        Style row_style = resolved_style();
        if (selection_.contains(node.key)) {
            Style selected = resolved_part_style("selected");
            selected.attrs = selected.attrs.with(Attr::Reverse);
            row_style = row_style.merge(selected);
        }
        if (cursor_.key().has_value() && cursor_.row() == row) {
            Style cursor_style = resolved_part_style("cursor");
            cursor_style.attrs = cursor_style.attrs.with(Attr::Underline);
            row_style = row_style.merge(cursor_style);
        }
        painter.fill(Rect{content.origin.x, y, content.size.width, 1},
                     row_style);

        const std::int32_t disclosure = disclosure_x(node);
        if (disclosure >= content.size.width) {
            continue;
        }
        if (node.depth > 0) {
            const std::int32_t connector_x =
                disclosure - static_cast<std::int32_t>(indent_.get());
            std::string connector =
                node.last_sibling ? glyphs.last_branch : glyphs.branch;
            for (std::int64_t cell = 1; cell < indent_.get(); ++cell) {
                connector += glyphs.horizontal;
            }
            painter.write_text(
                Point{content.origin.x + connector_x, y}, connector,
                row_style.merge(resolved_part_style("connector")));
        }
        const bool can_expand = expandable(node.key);
        const std::string disclosure_text =
            !can_expand
                ? " "
                : (is_expanded(node.key) ? glyphs.expanded : glyphs.collapsed);
        painter.write_text(Point{content.origin.x + disclosure, y},
                           disclosure_text,
                           row_style.merge(resolved_part_style("disclosure")));

        std::string body = " " + label_for(node.key);
        std::string status_text;
        const auto status = branch_status_.find(node.key);
        std::size_t status_offset = std::string::npos;
        if (status != branch_status_.end()) {
            status_offset = text::text_width(body);
            if (status->second.state == TreeBranchState::Loading) {
                status_text = " ";
                status_text += kLoadingPlaceholder;
            } else if (status->second.state == TreeBranchState::Error) {
                status_text = " ";
                status_text += kErrorMarker;
                if (!status->second.message.empty()) {
                    status_text += " ";
                    status_text += status->second.message;
                }
                status_text += " [retry]";
            }
            body += status_text;
        }
        const std::int32_t body_x = disclosure + 1;
        const std::int32_t available = content.size.width - body_x;
        painter.write_text(
            Point{content.origin.x + body_x, y},
            ellipsize(body, available, layout::EllipsisPlacement::End),
            row_style);
        if (status != branch_status_.end() &&
            status_offset != std::string::npos &&
            body_x + static_cast<std::int32_t>(status_offset) <
                content.size.width) {
            const Style status_style =
                status->second.state == TreeBranchState::Error
                    ? resolved_part_style("branch-error")
                    : resolved_part_style("branch-loading");
            painter.write_text(
                Point{content.origin.x + body_x +
                          static_cast<std::int32_t>(status_offset),
                      y},
                ellipsize(status_text,
                          content.size.width - body_x -
                              static_cast<std::int32_t>(status_offset),
                          layout::EllipsisPlacement::End),
                row_style.merge(status_style));
        }
    }
}

void TreeView::on_enter_presentation_state(PresentationState state) {
    if (state == PresentationState::Empty) {
        cursor_.scroll_to(0, 0, {});
        scroll_.scroll_to(0, 0, {});
        set_interaction("cursor", "none");
        if (model_.size() == 0) {
            selection_.clear();
            expanded_.clear();
            loaded_.clear();
            branch_status_.clear();
            set_interaction("selected", "none");
            set_interaction("expanded", "none");
        }
    }
}

Size TreeView::on_measure(layout::LayoutContext&, Size available) {
    return available;
}

void TreeView::on_arrange(layout::LayoutContext&, Rect) {
    keep_cursor_visible();
}

void TreeView::diagnose(std::string message) const {
    if (tree() != nullptr) {
        tree()->diagnose(std::move(message));
    }
}

void TreeView::register_commands() {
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
    ensure("tree.expand", "Expand tree node");
    ensure("tree.collapse", "Collapse tree node");
    ensure("tree.toggle", "Toggle tree node");
    ensure("tree.cursor_move", "Move tree cursor",
           {{"delta", commands::ArgKind::Integer, true}});
    ensure("tree.cursor_page", "Move tree cursor by pages",
           {{"delta", commands::ArgKind::Integer, true}});
    ensure("tree.cursor_edge", "Move tree cursor to edge",
           {{"edge", commands::ArgKind::String, true}});
    ensure("tree.cursor_parent", "Move tree cursor to parent");
    ensure("tree.cursor_child", "Move tree cursor to child");
    ensure("tree.select_toggle", "Toggle tree selection");
    ensure("tree.select_clear", "Clear tree selection");

    std::weak_ptr<int> guard = alive_;
    const auto add = [this, guard](std::string id,
                                   commands::CommandHandler handler) {
        command_handlers_.push_back(commands_->add_handler(
            std::move(id), commands::HandlerTier::WidgetLocal,
            std::string(this->id()), nullptr,
            [guard, handler = std::move(handler)](
                const commands::CommandContext& context) {
                return guard.expired() ? commands::CommandResult::failed(
                                             "tree view was destroyed")
                                       : handler(context);
            }));
    };
    add("tree.expand", [this](const commands::CommandContext&) {
        expand_cursor();
        return commands::CommandResult::completed();
    });
    add("tree.collapse", [this](const commands::CommandContext&) {
        collapse_cursor();
        return commands::CommandResult::completed();
    });
    add("tree.toggle", [this](const commands::CommandContext&) {
        toggle_cursor();
        return commands::CommandResult::completed();
    });
    add("tree.cursor_move", [this](const commands::CommandContext& context) {
        move_cursor(context.args.value<std::int64_t>("delta", 0));
        return commands::CommandResult::completed();
    });
    add("tree.cursor_page", [this](const commands::CommandContext& context) {
        move_cursor_page(context.args.value<std::int64_t>("delta", 0));
        return commands::CommandResult::completed();
    });
    add("tree.cursor_edge", [this](const commands::CommandContext& context) {
        const std::string edge = context.args.value("edge", "");
        if (edge != "start" && edge != "end") {
            return commands::CommandResult::failed(
                command_error("cursor_edge", "edge must be start or end"));
        }
        move_cursor_edge(edge == "end");
        return commands::CommandResult::completed();
    });
    add("tree.cursor_parent", [this](const commands::CommandContext&) {
        move_cursor_parent();
        return commands::CommandResult::completed();
    });
    add("tree.cursor_child", [this](const commands::CommandContext&) {
        move_cursor_child();
        return commands::CommandResult::completed();
    });
    add("tree.select_toggle", [this](const commands::CommandContext&) {
        toggle_selection();
        return commands::CommandResult::completed();
    });
    add("tree.select_clear", [this](const commands::CommandContext&) {
        clear_selection();
        return commands::CommandResult::completed();
    });
}

void TreeView::register_input_handlers() {
    if (router_ == nullptr) {
        return;
    }
    std::weak_ptr<int> guard = alive_;
    router_handlers_.push_back(router_->add_handler(
        *this, "input.key.pressed", [guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::string key = context.event().payload.value("key", "");
            bool handled = true;
            if (key == "Up") {
                context.dispatch_command("tree.cursor_move", {{"delta", -1}});
            } else if (key == "Down") {
                context.dispatch_command("tree.cursor_move", {{"delta", 1}});
            } else if (key == "PageUp") {
                context.dispatch_command("tree.cursor_page", {{"delta", -1}});
            } else if (key == "PageDown") {
                context.dispatch_command("tree.cursor_page", {{"delta", 1}});
            } else if (key == "Home") {
                context.dispatch_command("tree.cursor_edge",
                                         {{"edge", "start"}});
            } else if (key == "End") {
                context.dispatch_command("tree.cursor_edge", {{"edge", "end"}});
            } else if (key == "Left") {
                context.dispatch_command("tree.collapse");
            } else if (key == "Right") {
                context.dispatch_command("tree.expand");
            } else if (key == "Enter") {
                context.dispatch_command("tree.toggle");
            } else if (key == "Space") {
                context.dispatch_command("tree.select_toggle");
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
                scroll_rows(-delta * 3);
                context.mark_handled();
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.pressed",
        [this, guard](events::EventContext& context) {
            if (guard.expired()) {
                return;
            }
            const std::int32_t x =
                context.event().payload.value("x", content_rect().origin.x) -
                content_rect().origin.x;
            const std::int32_t y =
                context.event().payload.value("y", content_rect().origin.y) -
                content_rect().origin.y;
            if (x >= 0 && y >= 0 && y < content_rect().size.height &&
                scroll_.row() + static_cast<RowIndex>(y) < projection_.size()) {
                click_row(scroll_.row() + static_cast<RowIndex>(y), x);
                context.mark_handled();
            }
        }));
}

void TreeView::on_mount() {
    commands_ = tree() != nullptr ? tree()->command_registry() : nullptr;
    router_ = tree() != nullptr ? tree()->router() : nullptr;
    register_commands();
    register_input_handlers();
    rebuild_projection();
}

void TreeView::on_unmount() { detach_runtime_services(); }

void TreeView::detach_runtime_services() {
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
}

nlohmann::json TreeView::inspect() const {
    nlohmann::json out = DataWidget::inspect();
    const VisibleRange range = visible_range();
    nlohmann::json items = nlohmann::json::array();
    for (RowIndex row = range.first; row < range.end(); ++row) {
        const VisibleNode& node = projection_[row];
        nlohmann::json item = {
            {"role", "treeitem"},
            {"key", node.key},
            {"label", label_for(node.key)},
            {"level", node.depth + 1},
            {"position_in_set", node.position_in_set},
            {"set_size", node.set_size},
            {"selected", selection_.contains(node.key)},
            {"cursor", cursor_.key().has_value() && cursor_.row() == row},
        };
        if (expandable(node.key)) {
            item["expanded"] = is_expanded(node.key);
        }
        const auto status = branch_status_.find(node.key);
        if (status != branch_status_.end()) {
            item["branch_state"] = branch_state_name(status->second.state);
            if (!status->second.message.empty()) {
                item["description"] = status->second.message;
            }
        }
        items.push_back(std::move(item));
    }
    out["accessibility"] = {{"role", "tree"},
                            {"set_size", projection_.size()},
                            {"items", std::move(items)}};

    nlohmann::json branches = nlohmann::json::array();
    for (const auto& [key, status] : branch_status_) {
        branches.push_back({
            {"key", key},
            {"state", branch_state_name(status.state)},
            {"message", status.message.empty()
                            ? nlohmann::json(nullptr)
                            : nlohmann::json(status.message)},
        });
    }
    out["tree_view"] = {
        {"model", model_.id()},
        {"node_key", model_.node_key_field()},
        {"model_size", model_.size()},
        {"visible_size", projection_.size()},
        {"lazy", lazy_.get()},
        {"indent", indent_.get()},
        {"connectors", connectors_.get()},
        {"effective_connectors",
         style::glyph_set_kind_name(selected_glyph_kind(*this))},
        {"cursor_key",
         cursor_.key().has_value() ? *cursor_.key() : nlohmann::json(nullptr)},
        {"cursor_row", cursor_.row()},
        {"selection_keys", selection_.keys()},
        {"expanded_keys", expanded_keys()},
        {"branch_states", std::move(branches)},
        {"scroll_key",
         scroll_.key().has_value() ? *scroll_.key() : nlohmann::json(nullptr)},
        {"scroll_row", scroll_.row()},
        {"visible_range",
         {{"first", range.first},
          {"count", range.count},
          {"overscan_first", range.overscan_first},
          {"overscan_count", range.overscan_count}}},
    };
    return out;
}

} // namespace avui::widgets
