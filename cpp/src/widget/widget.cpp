// Widget base implementation — file 05 §6.1 (AVUI-WID-001…006), file 02
// §3.4 (AVUI-STA-001/003/006).
#include <avui/widget/widget.hpp>

#include <algorithm>
#include <cctype>
#include <utility>

#include <avui/runtime/scope.hpp>
#include <avui/widget/widget_tree.hpp>

namespace avui {

DuplicateIdError::DuplicateIdError(std::string id,
                                   std::string existing_provenance,
                                   std::string incoming_provenance)
    : WidgetError("widget.duplicate-id: id '" + id +
                  "' is already claimed (existing claimant provenance: " +
                  existing_provenance + ", incoming claimant provenance: " +
                  incoming_provenance + ") (AVUI-DOM-006)",
                  [&] {
                      Error::Options options;
                      options.code = "runtime.duplicate_widget_id";
                      options.scope = ErrorScope::Widget;
                      options.remediation =
                          "Correct the widget identity, state, or tree "
                          "operation.";
                      return options;
                  }()),
      id_(std::move(id)), existing_provenance_(std::move(existing_provenance)),
      incoming_provenance_(std::move(incoming_provenance)) {}

namespace {

// ASCII case-insensitive equality for pseudo-state projections of
// interaction-dimension values.
bool ascii_iequals(std::string_view a, std::string_view b) {
    if (a.size() != b.size()) {
        return false;
    }
    for (std::size_t i = 0; i < a.size(); ++i) {
        const char ca =
            static_cast<char>(std::tolower(static_cast<unsigned char>(a[i])));
        const char cb =
            static_cast<char>(std::tolower(static_cast<unsigned char>(b[i])));
        if (ca != cb) {
            return false;
        }
    }
    return true;
}

} // namespace

Widget::Widget(WidgetConfig config)
    : id_(std::move(config.id)), id_provenance_(config.id_provenance),
      type_name_(std::move(config.type_name)),
      style_role_(std::move(config.style_role)), min_size_(config.min_size),
      max_size_(config.max_size),
      source_location_(std::move(config.source_location)),
      focusable_(config.focusable), tab_index_(config.tab_index),
      activation_command_(std::move(config.activation_command)) {
    if (id_.empty()) {
        throw WidgetError(
            "widget.identity: widget id must be non-empty (AVUI-DOM-006)");
    }
    if (type_name_.empty()) {
        throw WidgetError("widget.identity: widget type name must be non-empty "
                          "(AVUI-WID-002)");
    }
    // The style role is carried as a bare tag with Provenance::Code so the
    // style chain's class tier and tag queries match it (see header note).
    if (style_role_.empty()) {
        style_role_ = type_name_;
        for (auto& c : style_role_) {
            c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
        }
    }
    tags::Tag role_tag = tags::Tag::parse(style_role_, "widget.style-role");
    tags_.push_back(
        tags::TagAssignment{std::move(role_tag), tags::Provenance::Code});
    for (const auto& t : config.tags) {
        assign_tag(t.tag, t.provenance);
    }
    // Property invalidation routes through the tree once mounted; the
    // coordinator always counts (AVUI-STA-006 accounting).
    property_host_.set_invalidation_sink(
        [this](InvalidationClass ic, const PropertyBase& property) {
            handle_property_invalidation(ic, property);
        });
}

Widget::~Widget() {
    alive_.reset(); // queued hook lambdas become no-ops
    if (tree_ != nullptr) {
        // Destroyed while mounted: a contract violation, but the indexes
        // must not dangle (AVUI-DOM-006, AVUI-FOC-004).
        tree_->notify_widget_destroyed(*this);
    }
}

// --- tags (AVUI-TAG-002/005/013) ---

bool Widget::is_derived_tag(const tags::Tag& tag) const noexcept {
    return std::any_of(
        derived_tags_.begin(), derived_tags_.end(),
        [&tag](const DerivedTagEntry& entry) { return entry.tag == tag; });
}

namespace {

[[noreturn]] void throw_derived_tag_read_only(const tags::Tag& tag) {
    throw tags::TagError(
        tags::TagError::Reason::DerivedTagReadOnly, tag.text(), {},
        "registered derived tags are read-only and change only when a "
        "declared property dependency invalidates (AVUI-TAG-006)");
}

} // namespace

void Widget::assign_tag(tags::Tag tag, tags::Provenance provenance) {
    if (is_derived_tag(tag)) {
        throw_derived_tag_read_only(tag);
    }
    tags::validate_assignment(tag, provenance);
    const tags::TagAssignment assignment{tag, provenance};
    if (std::find(tags_.begin(), tags_.end(), assignment) != tags_.end()) {
        return; // same authority re-assigning the same tag: no-op
    }
    tags_.push_back(assignment);
    if (tree_ != nullptr) {
        // Transactional index update (AVUI-TAG-013): mutation + index apply
        // in this same UI-thread step; style re-resolution follows because
        // selectors match tags.
        if (tree_->tag_index() != nullptr && lifecycle_ == Lifecycle::MOUNTED) {
            tree_->tag_index()->notify_tag_added(*this, tag, provenance);
        }
        if (tree_->style_engine() != nullptr) {
            tree_->style_engine()->invalidate_state(*this);
        }
        mark_invalidated(InvalidationClass::Style);
    }
}

bool Widget::unassign_tag(const tags::Tag& tag, tags::Provenance provenance) {
    if (is_derived_tag(tag)) {
        throw_derived_tag_read_only(tag);
    }
    // AVUI-TAG-005: removal by one authority removes only its own assignment.
    const auto it = std::find(tags_.begin(), tags_.end(),
                              tags::TagAssignment{tag, provenance});
    if (it == tags_.end()) {
        return false;
    }
    tags_.erase(it);
    if (tree_ != nullptr) {
        if (tree_->tag_index() != nullptr && lifecycle_ == Lifecycle::MOUNTED) {
            tree_->tag_index()->notify_tag_removed(*this, tag, provenance);
        }
        if (tree_->style_engine() != nullptr) {
            tree_->style_engine()->invalidate_state(*this);
        }
        mark_invalidated(InvalidationClass::Style);
    }
    return true;
}

void Widget::register_derived_tag(
    tags::Tag tag, tags::Provenance provenance,
    std::vector<std::string> dependencies,
    std::function<bool(const nlohmann::json&)> derivation) {
    tags::validate_assignment(tag, provenance);
    if (!derivation) {
        throw WidgetError(
            "widget.derived-tag: derivation callback must be callable");
    }
    if (dependencies.empty()) {
        throw WidgetError("widget.derived-tag: tag '" + tag.text() +
                          "' must declare at least one property dependency");
    }
    if (is_derived_tag(tag)) {
        throw WidgetError("widget.derived-tag: duplicate derivation for tag '" +
                          tag.text() + "'");
    }
    if (std::any_of(tags_.begin(), tags_.end(), [&tag](const auto& assignment) {
            return assignment.tag == tag;
        })) {
        throw WidgetError("widget.derived-tag: tag '" + tag.text() +
                          "' already has a direct assignment");
    }

    for (const std::string& dependency : dependencies) {
        if (dependency.empty()) {
            throw WidgetError(
                "widget.derived-tag: property dependency must be non-empty");
        }
        if (std::count(dependencies.begin(), dependencies.end(), dependency) >
            1) {
            throw WidgetError("widget.derived-tag: duplicate property "
                              "dependency '" +
                              dependency + "'");
        }
        if (property_host_.find(dependency) == nullptr) {
            throw WidgetError(
                "widget.derived-tag: unknown property dependency '" +
                dependency + "'");
        }
    }

    DerivedTagEntry entry{std::move(tag),
                          provenance,
                          std::move(dependencies),
                          std::move(derivation),
                          1,
                          0,
                          {},
                          false};
    const bool active = evaluate_derived_tag(entry);
    derived_tags_.push_back(std::move(entry));
    apply_derived_tag(derived_tags_.size() - 1, active);
}

void Widget::handle_property_invalidation(InvalidationClass invalidation,
                                          const PropertyBase& property) {
    std::vector<std::string> affected;
    for (const DerivedTagEntry& entry : derived_tags_) {
        if (std::find(entry.dependencies.begin(), entry.dependencies.end(),
                      property.name()) != entry.dependencies.end()) {
            affected.push_back(entry.tag.text());
        }
    }
    for (const std::string& tag : affected) {
        recompute_derived_tag(tag);
    }
    mark_invalidated(invalidation);
}

void Widget::recompute_derived_tag(std::string_view normalized_tag) {
    const auto found =
        std::find_if(derived_tags_.begin(), derived_tags_.end(),
                     [normalized_tag](const DerivedTagEntry& entry) {
                         return entry.tag.text() == normalized_tag;
                     });
    if (found == derived_tags_.end()) {
        return;
    }
    ++found->evaluations;
    bool active = false;
    try {
        active = evaluate_derived_tag(*found);
        found->last_error.clear();
    } catch (const std::exception&) {
        ++found->failures;
        found->last_error = "derived-tag.derivation-failed";
    } catch (...) {
        ++found->failures;
        found->last_error = "derived-tag.derivation-failed";
    }
    apply_derived_tag(
        static_cast<std::size_t>(std::distance(derived_tags_.begin(), found)),
        active);
}

bool Widget::evaluate_derived_tag(const DerivedTagEntry& entry) const {
    nlohmann::json values = nlohmann::json::object();
    for (const std::string& dependency : entry.dependencies) {
        const PropertyBase* property = property_host_.find(dependency);
        if (property == nullptr) {
            throw WidgetError("widget.derived-tag: property dependency '" +
                              dependency + "' is no longer registered");
        }
        values[dependency] = property->value_json();
    }
    return entry.derivation(values);
}

void Widget::apply_derived_tag(std::size_t index, bool active) {
    DerivedTagEntry& entry = derived_tags_.at(index);
    if (entry.active == active) {
        return;
    }
    const tags::TagAssignment assignment{entry.tag, entry.provenance};
    if (active) {
        tags_.push_back(assignment);
    } else {
        const auto found = std::find(tags_.begin(), tags_.end(), assignment);
        if (found != tags_.end()) {
            tags_.erase(found);
        }
    }
    entry.active = active;

    if (tree_ == nullptr) {
        return;
    }
    if (tree_->tag_index() != nullptr && lifecycle_ == Lifecycle::MOUNTED) {
        if (active) {
            tree_->tag_index()->notify_tag_added(*this, entry.tag,
                                                 entry.provenance);
        } else {
            tree_->tag_index()->notify_tag_removed(*this, entry.tag,
                                                   entry.provenance);
        }
    }
    if (tree_->style_engine() != nullptr) {
        tree_->style_engine()->invalidate_state(*this);
    }
    mark_invalidated(InvalidationClass::Style);
}

// --- state dimensions (Table 3.7) ---

void Widget::set_visibility(Visibility v) {
    if (v == visibility_) {
        return;
    }
    const Visibility old = visibility_;
    std::vector<std::pair<Widget*, bool>> before;
    if (tree_ != nullptr) {
        before = tree_->effective_visibility(*this);
    }
    visibility_ = v;
    // COLLAPSED changes layout claims; HIDDEN only paints (Table 3.7).
    const bool structural =
        v == Visibility::COLLAPSED || old == Visibility::COLLAPSED;
    mark_invalidated(structural ? InvalidationClass::Arrange
                                : InvalidationClass::Paint);
    if (tree_ != nullptr) {
        tree_->post_visibility_edges(*this, before);
        if (tree_->focus_manager() != nullptr) {
            // Visibility is a FOC-002 eligibility term.
            tree_->focus_manager()->reevaluate("visibility-changed");
        }
    }
}

void Widget::set_enablement(Enablement e) {
    if (e == enablement_) {
        return;
    }
    enablement_ = e;
    if (tree_ != nullptr && tree_->style_engine() != nullptr) {
        // `:disabled` pseudo-state projection changed (AVUI-STY-003).
        tree_->style_engine()->invalidate_state(*this);
    }
    mark_invalidated(InvalidationClass::Style);
    if (tree_ != nullptr && tree_->focus_manager() != nullptr) {
        tree_->focus_manager()->reevaluate("enablement-changed");
    }
}

void Widget::set_availability(Availability a) {
    if (a == availability_) {
        return;
    }
    availability_ = a;
    if (tree_ != nullptr && tree_->style_engine() != nullptr) {
        // `:loading` / `:unavailable` / `:error` projections changed.
        tree_->style_engine()->invalidate_state(*this);
    }
    mark_invalidated(InvalidationClass::Style);
    if (tree_ != nullptr && tree_->focus_manager() != nullptr) {
        tree_->focus_manager()->reevaluate("availability-changed");
    }
}

bool Widget::pseudo_state(std::string_view name) const {
    // The closed pseudo-state set (file 04 §5.5.1); matching only, no new
    // state storage (AVUI-STA-001).
    if (name == "disabled") {
        return enablement_ == Enablement::DISABLED;
    }
    if (name == "loading") {
        return availability_ == Availability::LOADING;
    }
    if (name == "unavailable") {
        return availability_ == Availability::UNAVAILABLE;
    }
    if (name == "error") {
        return availability_ == Availability::ERROR;
    }
    if (name == "focus") {
        return tree_ != nullptr && tree_->focus_state(*this) == Focus::FOCUSED;
    }
    if (name == "focus-within") {
        return tree_ != nullptr &&
               tree_->focus_state(*this) == Focus::FOCUS_WITHIN;
    }
    if (name == "hover") {
        return pointer_hovered_;
    }
    // Interaction-dimension projections: selected / checked / hover /
    // pressed / invalid hold iff some declared dimension currently holds
    // that value (AVUI-WID-004).
    for (const auto& [dim, entry] : interactions_) {
        (void)dim;
        if (ascii_iequals(entry.second, name)) {
            return true;
        }
    }
    return false;
}

void Widget::set_pointer_hovered(bool hovered) const {
    if (pointer_hovered_ == hovered) {
        return;
    }
    pointer_hovered_ = hovered;
    Widget* self = const_cast<Widget*>(this);
    if (tree_ != nullptr && tree_->style_engine() != nullptr) {
        tree_->style_engine()->invalidate_state(*this);
    }
    self->mark_invalidated(InvalidationClass::Style);
}

// --- interaction dimensions (AVUI-WID-004) ---

void Widget::declare_interaction_dimension(std::string name,
                                           std::vector<std::string> values,
                                           std::string initial) {
    if (values.empty()) {
        throw WidgetError("widget.interaction: dimension '" + name +
                          "' declares no values (AVUI-WID-004)");
    }
    if (std::find(values.begin(), values.end(), initial) == values.end()) {
        throw WidgetError("widget.interaction: initial value '" + initial +
                          "' of dimension '" + name +
                          "' is outside the declared set (AVUI-WID-004)");
    }
    if (interactions_.count(name) != 0) {
        throw WidgetError("widget.interaction: dimension '" + name +
                          "' already declared (AVUI-WID-004)");
    }
    interactions_.emplace(
        std::move(name), std::make_pair(std::move(values), std::move(initial)));
}

bool Widget::set_interaction(std::string_view dimension,
                             std::string_view value) {
    const auto it = interactions_.find(std::string(dimension));
    if (it == interactions_.end()) {
        throw WidgetError("widget.interaction: undeclared dimension '" +
                          std::string(dimension) + "' (AVUI-WID-004)");
    }
    const auto& declared = it->second.first;
    if (std::find(declared.begin(), declared.end(), value) == declared.end()) {
        // Values outside the declared set are rejected at validation time.
        throw WidgetError("widget.interaction: value '" + std::string(value) +
                          "' outside the declared set of dimension '" +
                          std::string(dimension) + "' (AVUI-WID-004)");
    }
    if (it->second.second == value) {
        return false; // equal assignment: no invalidation (AVUI-STA-006)
    }
    it->second.second = std::string(value);
    if (tree_ != nullptr && tree_->style_engine() != nullptr) {
        tree_->style_engine()->invalidate_state(*this);
    }
    mark_invalidated(InvalidationClass::Style);
    return true;
}

const std::string* Widget::interaction(std::string_view dimension) const {
    const auto it = interactions_.find(std::string(dimension));
    return it == interactions_.end() ? nullptr : &it->second.second;
}

// --- tree links ---

std::string Widget::structural_path() const {
    // Diagnostics only (file 02 §3.3.1 item 3, AVUI-DOM-007): never a
    // stable reference.
    std::vector<const Widget*> chain;
    for (const Widget* w = this; w != nullptr; w = w->parent_) {
        chain.push_back(w);
    }
    std::string path;
    for (auto it = chain.rbegin(); it != chain.rend(); ++it) {
        const Widget* w = *it;
        if (w->parent_ == nullptr) {
            path += w->id_;
        } else {
            std::size_t index = 0;
            const auto& siblings = w->parent_->children_;
            while (index < siblings.size() && siblings[index].get() != w) {
                ++index;
            }
            path += "/child[" + std::to_string(index) + "]";
        }
    }
    return path;
}

Widget& Widget::add_child(std::unique_ptr<Widget> child) {
    if (child == nullptr) {
        throw WidgetError("widget.tree: null child");
    }
    if (lifecycle_ != Lifecycle::UNMOUNTED ||
        child->lifecycle_ != Lifecycle::UNMOUNTED) {
        // Structural mutation of mounted trees goes through the WidgetTree.
        throw WidgetError(
            "widget.tree: add_child applies only to unmounted subtrees; use "
            "WidgetTree::mount for mounted trees (AVUI-REN-009)");
    }
    if (child->parent_ != nullptr) {
        throw WidgetError("widget.tree: child '" + child->id_ +
                          "' already has a parent (exactly one parent, "
                          "AVUI-WID-001)");
    }
    for (const Widget* w = this; w != nullptr; w = w->parent_) {
        if (w == child.get()) {
            throw WidgetError("widget.tree: cycle through '" + child->id_ +
                              "'");
        }
    }
    child->parent_ = this;
    children_.push_back(std::move(child));
    on_children_changed();
    return *children_.back();
}

// --- layout (§6.1.1 item 3) ---

namespace {
std::int32_t clamp_extent(std::int32_t v, std::int32_t lo, std::int32_t hi,
                          std::int32_t available) {
    v = std::max(v, lo);
    v = std::min(v, hi);
    v = std::min(v, std::max(available, 0));
    return v;
}
} // namespace

Size Widget::measure(layout::LayoutContext& ctx, Size available) {
    // Pure and idempotent (AVUI-REN-006): on_measure computes the intrinsic
    // size; the declared min/max constraints clamp it, and the result never
    // exceeds the available extent (same wrapping semantics as paint).
    const Size intrinsic = on_measure(ctx, available);
    measured_ = Size{clamp_extent(intrinsic.width, min_size_.width,
                                  max_size_.width, available.width),
                     clamp_extent(intrinsic.height, min_size_.height,
                                  max_size_.height, available.height)};
    return measured_;
}

void Widget::arrange(layout::LayoutContext& ctx, Rect frame) {
    frame_ = frame;
    const layout::BoxRects resolved = layout::resolve_box(frame, box_);
    content_ = resolved.content;
    collapsed_ = resolved.collapsed;
    collapse_presentation_ = resolved.presentation;
    on_arrange(ctx, content_);
}

Size Widget::on_measure(layout::LayoutContext&, Size) { return Size{0, 0}; }
void Widget::on_arrange(layout::LayoutContext&, Rect) {}

// Legacy Paintable overloads (M1b path; the wired path uses the LayoutNode
// overloads via the LayoutEngine).
Size Widget::measure(Size available) {
    layout::LayoutContext ctx;
    return measure(ctx, available);
}
void Widget::arrange(Rect final_rect) {
    layout::LayoutContext ctx;
    arrange(ctx, final_rect);
}

void Widget::set_box_model(layout::BoxModel box) {
    box_ = box;
    mark_invalidated(InvalidationClass::Arrange);
}

// --- paint (AVUI-REN-004/006) ---

void Widget::paint(Painter& painter) const {
    // HIDDEN is not painted; COLLAPSED consumes no layout space (Table 3.7).
    if (visibility_ != Visibility::VISIBLE) {
        return;
    }
    const layout::BoxRects box = layout::resolve_box(frame_, box_);
    // Margin is never paintable. Framework decoration may use this bordered
    // surface (Frame does so in its override); ordinary extension painting is
    // narrowed again to content below. sub_painter() preserves the screen-
    // coordinate origin while intersecting every ancestor (AVUI-REN-004).
    Painter bounded = painter.sub_painter(box.bordered);
    if (collapsed_) {
        // §5.4.4 collapse presentation: a single `·` at 1x1, otherwise
        // nothing (borders are the M3e container concern).
        if (collapse_presentation_ == layout::CollapsePresentation::Dot) {
            bounded.write_text(box.bordered.origin, "\xc2\xb7", Style{});
        }
        painter.absorb_dropped(bounded.dropped_writes());
        return;
    }
    Painter self_surface = bounded.sub_painter(content_);
    on_paint(self_surface);
    bounded.absorb_dropped(self_surface.dropped_writes());
    if (clips_children_) {
        Painter children = bounded.sub_painter(content_);
        paint_children(children);
        bounded.absorb_dropped(children.dropped_writes());
    } else {
        paint_children(bounded);
    }
    painter.absorb_dropped(bounded.dropped_writes());
}

std::optional<Cursor> Widget::cursor_request() const {
    if (tree_ == nullptr || tree_->focus_manager() == nullptr) {
        return std::nullopt;
    }
    const events::Node* focused = tree_->focus_manager()->focused();
    if (focused == nullptr || !events::within_subtree(*focused, *this)) {
        return std::nullopt;
    }
    const Widget* widget = dynamic_cast<const Widget*>(focused);
    return widget != nullptr ? widget->on_cursor_request() : std::nullopt;
}

void Widget::on_paint(Painter&) const {}

void Widget::paint_children(Painter& painter) const {
    for (const auto& child : children_) {
        child->paint(painter);
    }
}

bool Widget::set_clips_children(bool clips) {
    if (clips == clips_children_) {
        return false;
    }
    clips_children_ = clips;
    mark_invalidated(InvalidationClass::Paint);
    return true;
}

// --- events::Node surface ---

void Widget::set_focusable(bool v) {
    focusable_ = v;
    if (tree_ != nullptr && tree_->focus_manager() != nullptr) {
        tree_->focus_manager()->reevaluate("focusability-changed");
    }
}

std::string Widget::address() const {
    // Address scope is fixed at mount: overlay-owned subtrees use the
    // app/overlay/widget chain, while view-owned widgets retain their
    // app/view/widget identity through temporary overlay reparenting.
    if (tree_ != nullptr) {
        return tree_->widget_address(*this);
    }
    return "avui://app/avui/view/main/widget/" + encode_segment(id_);
}

// --- style ---

void Widget::set_instance_style(Style style) {
    instance_style_ = style;
    if (tree_ != nullptr && tree_->style_engine() != nullptr) {
        tree_->style_engine()->invalidate_state(*this);
    }
    mark_invalidated(InvalidationClass::Style);
}

void Widget::clear_instance_style() {
    if (!instance_style_) {
        return;
    }
    instance_style_.reset();
    if (tree_ != nullptr && tree_->style_engine() != nullptr) {
        tree_->style_engine()->invalidate_state(*this);
    }
    mark_invalidated(InvalidationClass::Style);
}

bool Widget::set_theme_scope(
    std::shared_ptr<const style::CompiledTheme> theme) {
    style::StyleEngine* engine =
        tree_ != nullptr ? tree_->style_engine() : nullptr;
    if (engine == nullptr) {
        // Unmounted: record the choice; WidgetTree materializes it at
        // mount (STY-012).
        if (theme == theme_scope_) {
            return false;
        }
        theme_scope_ = std::move(theme);
        return true;
    }
    if (theme == theme_scope_ && engine->theme_scope(*this) == theme) {
        return false; // same scope: nothing changes
    }
    theme_scope_ = theme;
    engine->set_theme_scope(*this, std::move(theme));
    mark_invalidated(InvalidationClass::Style);
    return true;
}

void Widget::set_stale_projection(bool v) {
    if (v == stale_projection_) {
        return;
    }
    stale_projection_ = v;
    if (tree_ != nullptr && tree_->style_engine() != nullptr) {
        tree_->style_engine()->invalidate_state(*this);
    }
    mark_invalidated(InvalidationClass::Style);
}

const Style& Widget::resolved_style() const {
    static const Style fallback{};
    if (tree_ == nullptr || tree_->style_engine() == nullptr) {
        return fallback;
    }
    return tree_->style_engine()->resolve(*this);
}

const Style& Widget::resolved_part_style(std::string_view part) const {
    if (tree_ == nullptr || tree_->style_engine() == nullptr) {
        return resolved_style();
    }
    return tree_->style_engine()->resolve_part(*this, part);
}

// --- inspection (AVUI-WID-005) ---

nlohmann::json Widget::inspect() const {
    nlohmann::json tags = nlohmann::json::array();
    for (const auto& t : tags_) {
        tags.push_back({{"tag", t.tag.text()},
                        {"provenance", tags::to_string(t.provenance)}});
    }
    nlohmann::json interaction = nlohmann::json::object();
    for (const auto& [dim, entry] : interactions_) {
        interaction[dim] = entry.second;
    }
    nlohmann::json fields = nlohmann::json::array();
    for (const auto& f : persistence_fields_) {
        fields.push_back({{"key", f.key},
                          {"type", f.type},
                          {"default", f.default_value},
                          {"sensitivity", to_string(f.sensitivity)},
                          {"migration", f.migration}});
    }
    nlohmann::json parts = nlohmann::json::array();
    for (const auto& p : style_parts()) {
        parts.push_back(p);
    }
    nlohmann::json derived_tags = nlohmann::json::array();
    for (const auto& entry : derived_tags_) {
        derived_tags.push_back(
            {{"tag", entry.tag.text()},
             {"provenance", tags::to_string(entry.provenance)},
             {"dependencies", entry.dependencies},
             {"active", entry.active},
             {"evaluations", entry.evaluations},
             {"failures", entry.failures},
             {"last_error", entry.last_error}});
    }
    return {
        {"id", id_},
        {"type", type_name_},
        {"id_provenance", tags::to_string(id_provenance_)},
        {"tags", std::move(tags)},
        {"derived_tags", std::move(derived_tags)},
        {"lifecycle", to_string(lifecycle_)},
        {"visibility", to_string(visibility_)},
        {"enablement", to_string(enablement_)},
        {"availability", to_string(availability_)},
        {"interaction", std::move(interaction)},
        {"focusable", focusable_},
        {"tab_index", tab_index_},
        {"clips_children", clips_children_},
        {"mounted", mounted()},
        {"stale", stale_projection_},
        {"too_small", collapsed_},
        {"frame",
         {{"x", frame_.origin.x},
          {"y", frame_.origin.y},
          {"width", frame_.size.width},
          {"height", frame_.size.height}}},
        {"content",
         {{"x", content_.origin.x},
          {"y", content_.origin.y},
          {"width", content_.size.width},
          {"height", content_.size.height}}},
        {"measured",
         {{"width", measured_.width}, {"height", measured_.height}}},
        {"style_role", style_role_},
        {"style_parts", std::move(parts)},
        {"persistence_fields", std::move(fields)},
        {"structural_path", structural_path()},
        {"address", address()},
    };
}

// --- persistence declarations (AVUI-WID-006) ---

void Widget::declare_persistence_field(PersistenceField field) {
    if (field.key.empty()) {
        throw WidgetError(
            "widget.persistence: field key must be non-empty (AVUI-WID-006)");
    }
    for (const auto& f : persistence_fields_) {
        if (f.key == field.key) {
            throw WidgetError("widget.persistence: duplicate field key '" +
                              field.key + "' (AVUI-WID-006)");
        }
    }
    persistence_fields_.push_back(std::move(field));
}

nlohmann::json Widget::capture_persistence_field(std::string_view key) const {
    const auto declaration = std::find_if(
        persistence_fields_.begin(), persistence_fields_.end(),
        [key](const PersistenceField& field) { return field.key == key; });
    if (declaration == persistence_fields_.end()) {
        throw WidgetError("widget.persistence: undeclared field '" +
                          std::string(key) + "'");
    }
    const PropertyBase* property = property_host_.find(key);
    if (property == nullptr) {
        throw WidgetError("widget.persistence: field '" + std::string(key) +
                          "' has no capture adapter");
    }
    return property->value_json();
}

void Widget::restore_persistence_field(std::string_view key,
                                       const nlohmann::json& value) {
    const auto declaration = std::find_if(
        persistence_fields_.begin(), persistence_fields_.end(),
        [key](const PersistenceField& field) { return field.key == key; });
    if (declaration == persistence_fields_.end()) {
        throw WidgetError("widget.persistence: undeclared field '" +
                          std::string(key) + "'");
    }
    PropertyBase* property = property_host_.find(key);
    if (property == nullptr) {
        throw WidgetError("widget.persistence: field '" + std::string(key) +
                          "' has no restore adapter");
    }
    if (property->assign_json(value) == PropertyAssignStatus::Rejected) {
        throw WidgetError("widget.persistence: restore rejected field '" +
                          std::string(key) + "'");
    }
}

// --- typed events (Schema 5.3) ---

bool Widget::emit_event(std::string type, nlohmann::json payload) {
    if (tree_ == nullptr || lifecycle_ != Lifecycle::MOUNTED) {
        ++dropped_events_;
        return false;
    }
    return tree_->emit_widget_event(*this, std::move(type), std::move(payload));
}

// --- lifecycle plumbing (Table 6.1) ---

void Widget::ensure_created() {
    if (created_) {
        return;
    }
    created_ = true; // on_create runs at most once, even when it throws
    on_create();
}

void Widget::run_hook(HookKind kind) {
    switch (kind) {
    case HookKind::Mount:
        if (lifecycle_ == Lifecycle::MOUNTED) {
            on_mount();
        }
        break;
    case HookKind::Ready:
        if (lifecycle_ == Lifecycle::MOUNTED) {
            on_ready();
        }
        break;
    case HookKind::Show:
        if (lifecycle_ == Lifecycle::MOUNTED) {
            on_show();
        }
        break;
    case HookKind::Hide:
        if (lifecycle_ == Lifecycle::MOUNTED) {
            on_hide();
        }
        break;
    case HookKind::Suspend:
        if (lifecycle_ == Lifecycle::MOUNTED) {
            on_suspend();
        }
        break;
    case HookKind::Resume:
        if (lifecycle_ == Lifecycle::MOUNTED) {
            on_resume();
        }
        break;
    case HookKind::Unmount:
        // Fires while DISPOSING (already DISPOSED means dispose ran first;
        // the hook is dropped — dispose tears the scope down itself).
        if (lifecycle_ == Lifecycle::DISPOSING) {
            std::exception_ptr error;
            try {
                on_unmount();
            } catch (...) {
                error = std::current_exception();
            }
            if (scope_ != nullptr) {
                scope_->cancel(); // Table 6.1: on_unmount cancels the scope
            }
            if (error) {
                std::rethrow_exception(error);
            }
        } else {
            ++dropped_hooks_;
        }
        break;
    }
}

void Widget::mark_invalidated(InvalidationClass ic) {
    if (tree_ != nullptr) {
        tree_->mark_invalidated(*this, ic);
    }
}

void Widget::mark_content_paint_invalidated() {
    if (tree_ != nullptr) {
        tree_->mark_paint_invalidated(*this, content_);
    }
}

} // namespace avui
