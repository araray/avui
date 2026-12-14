// AVUI container widgets (M3e) — see the header for the contract notes.
// Measure/arrange delegate to the M2c policies (AVUI-LAY-002); the policies
// take the FRAME rect and apply the box model themselves, so on_arrange
// forwards arranged_rect() (the same call shape the M2c layout tests pin).
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#include <avui/widgets/containers.hpp>

#include <algorithm>
#include <stdexcept>
#include <utility>

#include <avui/commands/commands.hpp>
#include <avui/events/node.hpp>
#include <avui/events/router.hpp>
#include <avui/focus/focus_manager.hpp>
#include <avui/style/theme.hpp>
#include <avui/text/width.hpp>
#include <avui/widget/presentation.hpp>
#include <avui/widget/widget_tree.hpp>
#include <avui/widgets/spinner_catalog.hpp>
#include <avui/widgets/text_util.hpp>

namespace avui::widgets {

namespace detail {

WidgetConfig container_config(WidgetConfig config, std::string type_name) {
    if (config.type_name.empty() || config.type_name == "Widget") {
        // The registered external spelling (AVUI-WID-002); the style role
        // then defaults to the lowercased type name (M3a rule).
        config.type_name = std::move(type_name);
    }
    return config;
}

// Shared child painting through the content-rect clip chain (AVUI-REN-004):
// same origin, clip narrowed to the container's content rect; sub-painter
// drops are folded back into the parent's accounting.
void paint_children_clipped(const Widget& self, Painter& painter,
                            Rect content) {
    if (!self.clips_children()) {
        for (std::size_t i = 0; i < self.child_count(); ++i) {
            self.child_widget(i)->paint(painter);
        }
        return;
    }
    Painter sub = painter.sub_painter(content);
    for (std::size_t i = 0; i < self.child_count(); ++i) {
        self.child_widget(i)->paint(sub);
    }
    painter.absorb_dropped(sub.dropped_writes());
}

void validate_flex_item(const layout::FlexItem& item) {
    if (item.grow < 0 || item.grow > layout::kMaxFrWeight || item.shrink < 0 ||
        item.shrink > layout::kMaxFrWeight) {
        throw std::invalid_argument(
            "avui::widgets::Flex: grow/shrink weight must be in [0, 10000]");
    }
}

void validate_grid_placement(const layout::GridPlacement& placement) {
    constexpr std::size_t max_tracks = 4096;
    if (placement.row_span == 0 || placement.column_span == 0 ||
        placement.row >= max_tracks || placement.column >= max_tracks ||
        placement.row_span > max_tracks - placement.row ||
        placement.column_span > max_tracks - placement.column) {
        throw std::invalid_argument(
            "avui::widgets::Grid: placement exceeds the 4096-track bound");
    }
}

} // namespace detail

// ---------------------------------------------------------------------------
// ClippedContainer (shared clip + loading overlay base)
// ---------------------------------------------------------------------------

ClippedContainer::ClippedContainer(WidgetConfig config,
                                   std::string type_name)
    : Widget(detail::container_config(std::move(config),
                                     std::move(type_name))),
      loading_(&properties(), "loading", [] {
          PropertyDeclaration<bool> declaration;
          declaration.initial = false;
          declaration.invalidation = InvalidationClass::Paint;
          declaration.config_eligible = true;
          return declaration;
      }()),
      spinner_(&properties(), "spinner", [] {
          PropertyDeclaration<std::string> declaration;
          declaration.initial = kDefaultSpinnerName;
          declaration.normalize = [](const std::string& value) {
              return normalize_spinner(value);
          };
          declaration.invalidation = InvalidationClass::Paint;
          declaration.config_eligible = true;
          return declaration;
      }()) {
    loading_.add_observer([this](const bool&, const bool&) {
        sync_loading_timer();
    });
}

std::string ClippedContainer::normalize_spinner(const std::string& value) {
    if (value.empty()) {
        throw PropertyError("container.spinner: expected a spinner name");
    }
    if (default_spinner_registry().lookup(value) == nullptr) {
        throw PropertyError("container.spinner: no registered spinner "
                            "named '" +
                            value + "'");
    }
    return value;
}

const char* ClippedContainer::overlay_frame() const {
    if (!loading_.get()) {
        return nullptr;
    }
    const SpinnerSpec* spec = default_spinner_registry().lookup(spinner_.get());
    if (spec == nullptr) {
        return nullptr;
    }
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    if (scheduler != nullptr && scheduler->reduced_motion()) {
        return spec->frames[0].c_str();
    }
    const std::string* frame =
        default_spinner_registry().frame_at(spinner_.get(), loading_phase_);
    return frame != nullptr ? frame->c_str() : nullptr;
}

void ClippedContainer::sync_loading_timer() {
    loading_phase_ = 0;
    update_loading_timer();
}

void ClippedContainer::update_loading_timer() {
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    const bool want =
        mounted() && !loading_suspended_ && loading_.get() &&
        scheduler != nullptr && !scheduler->reduced_motion() &&
        default_spinner_registry().lookup(spinner_.get()) != nullptr;
    if (want && loading_timer_ == 0) {
        loading_scheduler_ = scheduler;
        std::weak_ptr<int> guard = loading_alive_;
        loading_timer_ = scheduler->call_every(
            kSpinnerTickMs,
            [this, guard] {
                if (!guard.expired()) {
                    loading_tick();
                }
            },
            widget_scope());
    } else if (!want && loading_timer_ != 0) {
        cancel_loading_timer();
    }
}

void ClippedContainer::cancel_loading_timer() {
    if (loading_timer_ != 0 && loading_scheduler_ != nullptr) {
        loading_scheduler_->cancel(loading_timer_);
    }
    loading_timer_ = 0;
    loading_scheduler_ = nullptr;
}

void ClippedContainer::loading_tick() {
    Scheduler* scheduler = tree() != nullptr ? tree()->scheduler() : nullptr;
    if (!mounted() || scheduler == nullptr) {
        return;
    }
    const SpinnerSpec* spec = default_spinner_registry().lookup(spinner_.get());
    if (scheduler->reduced_motion() || spec == nullptr) {
        // Self-heal: stop ticking and repaint the static marker.
        update_loading_timer();
        mark_content_paint_invalidated();
        return;
    }
    const std::int64_t cycle = static_cast<std::int64_t>(spec->frames.size()) *
                              spec->interval_frames;
    loading_phase_ = (loading_phase_ + 1) % cycle;
    mark_content_paint_invalidated();
}

void ClippedContainer::paint_children(Painter& painter) const {
    detail::paint_children_clipped(*this, painter, content_rect());
    paint_loading_overlay(painter);
}

void ClippedContainer::paint_loading_overlay(Painter& painter) const {
    const char* frame = overlay_frame();
    if (frame == nullptr) {
        return;
    }
    painter.write_text(content_rect().origin,
                      std::string(frame) + " " + kLoadingPlaceholder,
                      resolved_style());
}

void ClippedContainer::on_mount() { update_loading_timer(); }

void ClippedContainer::on_unmount() { cancel_loading_timer(); }

void ClippedContainer::on_suspend() {
    loading_suspended_ = true;
    update_loading_timer();
}

void ClippedContainer::on_resume() {
    loading_suspended_ = false;
    update_loading_timer();
}

void ClippedContainer::on_reduced_motion_changed(bool) {
    update_loading_timer();
}

void ClippedContainer::on_dispose() {
    cancel_loading_timer();
    Widget::on_dispose();
}

// ---------------------------------------------------------------------------
// Stack
// ---------------------------------------------------------------------------

Stack::Stack(WidgetConfig config, layout::Axis axis)
    : ClippedContainer(std::move(config), "Stack") {
    policy_.axis = axis;
}

void Stack::set_axis(layout::Axis axis) {
    if (policy_.axis != axis) {
        policy_.axis = axis;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Stack::set_gap(std::int32_t gap) {
    if (policy_.gap != gap) {
        policy_.gap = gap;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Stack::set_cross_fill(bool fill) {
    if (policy_.cross_fill != fill) {
        policy_.cross_fill = fill;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Stack::set_tracks(std::vector<layout::Length> tracks) {
    if (policy_.tracks != tracks) {
        policy_.tracks = std::move(tracks);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Stack::set_track(std::size_t child_index, layout::Length track) {
    if (child_index >= policy_.tracks.size()) {
        policy_.tracks.resize(child_index + 1, layout::Length::auto_());
    }
    if (policy_.tracks[child_index] != track) {
        policy_.tracks[child_index] = track;
        mark_invalidated(InvalidationClass::Measure);
    }
}

Size Stack::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void Stack::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

// ---------------------------------------------------------------------------
// Flex
// ---------------------------------------------------------------------------

Flex::Flex(WidgetConfig config, layout::Axis axis)
    : ClippedContainer(std::move(config), "Flex") {
    policy_.axis = axis;
}

void Flex::set_axis(layout::Axis axis) {
    if (policy_.axis != axis) {
        policy_.axis = axis;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Flex::set_gap(std::int32_t gap) {
    if (gap < 0) {
        throw std::invalid_argument(
            "avui::widgets::Flex: gap must be non-negative");
    }
    if (policy_.gap != gap) {
        policy_.gap = gap;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Flex::set_justify(layout::FlexJustify justify) {
    if (policy_.justify != justify) {
        policy_.justify = justify;
        mark_invalidated(InvalidationClass::Arrange);
    }
}

void Flex::set_align_items(layout::FlexAlign align) {
    if (align == layout::FlexAlign::Auto) {
        throw std::invalid_argument(
            "avui::widgets::Flex: align_items cannot be auto");
    }
    if (policy_.align_items != align) {
        policy_.align_items = align;
        mark_invalidated(InvalidationClass::Arrange);
    }
}

void Flex::set_items(std::vector<layout::FlexItem> items) {
    for (const layout::FlexItem& item : items) {
        detail::validate_flex_item(item);
    }
    if (policy_.items != items) {
        policy_.items = std::move(items);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Flex::set_item(std::size_t child_index, layout::FlexItem item) {
    detail::validate_flex_item(item);
    if (child_index >= policy_.items.size()) {
        policy_.items.resize(child_index + 1);
    }
    if (policy_.items[child_index] != item) {
        policy_.items[child_index] = item;
        mark_invalidated(InvalidationClass::Measure);
    }
}

Size Flex::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void Flex::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

// ---------------------------------------------------------------------------
// Grid
// ---------------------------------------------------------------------------

Grid::Grid(WidgetConfig config)
    : ClippedContainer(std::move(config), "Grid") {}

void Grid::set_rows(std::vector<layout::Length> rows) {
    if (rows.size() > 4096) {
        throw std::invalid_argument(
            "avui::widgets::Grid: at most 4096 row tracks are allowed");
    }
    if (policy_.rows != rows) {
        policy_.rows = std::move(rows);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Grid::set_columns(std::vector<layout::Length> columns) {
    if (columns.size() > 4096) {
        throw std::invalid_argument(
            "avui::widgets::Grid: at most 4096 column tracks are allowed");
    }
    if (policy_.columns != columns) {
        policy_.columns = std::move(columns);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Grid::set_placements(std::vector<layout::GridPlacement> placements) {
    for (const layout::GridPlacement& placement : placements) {
        detail::validate_grid_placement(placement);
    }
    if (policy_.placements != placements) {
        policy_.placements = std::move(placements);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Grid::set_placement(std::size_t child_index,
                         layout::GridPlacement placement) {
    detail::validate_grid_placement(placement);
    if (child_index >= policy_.placements.size()) {
        policy_.placements.resize(child_index + 1);
    }
    if (policy_.placements[child_index] != placement) {
        policy_.placements[child_index] = placement;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Grid::set_gaps(std::int32_t row_gap, std::int32_t column_gap) {
    if (row_gap < 0 || column_gap < 0) {
        throw std::invalid_argument(
            "avui::widgets::Grid: gaps must be non-negative");
    }
    if (policy_.row_gap != row_gap || policy_.column_gap != column_gap) {
        policy_.row_gap = row_gap;
        policy_.column_gap = column_gap;
        mark_invalidated(InvalidationClass::Measure);
    }
}

Size Grid::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void Grid::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

// ---------------------------------------------------------------------------
// Frame
// ---------------------------------------------------------------------------

Frame::Frame(WidgetConfig config)
    : ClippedContainer(std::move(config), "Frame"),
      title_(&properties(), "title",
             [] {
                 PropertyDeclaration<std::string> declaration;
                 declaration.normalize = [](const std::string& value) {
                     if (value.size() > kMaxFrameDecorationBytes) {
                         throw PropertyError(
                             "frame.title: exceeds the 4096-byte bound");
                     }
                     return value;
                 };
                 declaration.invalidation = InvalidationClass::Measure;
                 declaration.config_eligible = true;
                 return declaration;
             }()),
      footer_(&properties(), "footer",
              [] {
                  PropertyDeclaration<std::string> declaration;
                  declaration.normalize = [](const std::string& value) {
                      if (value.size() > kMaxFrameDecorationBytes) {
                          throw PropertyError(
                              "frame.footer: exceeds the 4096-byte bound");
                      }
                      return value;
                  };
                  declaration.invalidation = InvalidationClass::Measure;
                  declaration.config_eligible = true;
                  return declaration;
              }()),
      padding_(&properties(), "padding", [] {
          PropertyDeclaration<std::int64_t> declaration;
          declaration.normalize = [](std::int64_t value) {
              if (value < 0 || value > kMaxFramePadding) {
                  throw PropertyError(
                      "frame.padding: expected an integer in [0, 4096]");
              }
              return value;
          };
          declaration.invalidation = InvalidationClass::Measure;
          declaration.config_eligible = true;
          return declaration;
      }()) {
    layout::BoxModel box;
    box.border = layout::EdgeSizes::uniform(1);
    set_box_model(box);
    padding_.add_observer([this](std::int64_t, std::int64_t value) {
        layout::BoxModel updated = box_model();
        updated.padding =
            layout::EdgeSizes::uniform(static_cast<std::int32_t>(value));
        set_box_model(updated);
    });
}

nlohmann::json Frame::inspect() const {
    nlohmann::json out = Widget::inspect();
    out["frame"] = {{"title", title_.get()},
                    {"footer", footer_.get()},
                    {"padding", padding_.get()}};
    out["accessibility"] = {{"name", title_.get()}};
    return out;
}

Size Frame::on_measure(layout::LayoutContext& ctx, Size available) {
    Size measured = policy_.measure(ctx, *this, available);
    std::uint32_t decoration_width = 0;
    for (const std::string* value : {&title_.get(), &footer_.get()}) {
        if (!value->empty()) {
            decoration_width = std::max(
                decoration_width, text::text_width(first_line(*value)) + 4U);
        }
    }
    const std::int64_t requested = static_cast<std::int64_t>(decoration_width) +
                                   box_model().margin.horizontal();
    measured.width =
        std::max(measured.width,
                 static_cast<std::int32_t>(std::min<std::int64_t>(
                     requested, std::max<std::int32_t>(available.width, 0))));
    return measured;
}

void Frame::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

void Frame::paint(Painter& painter) const {
    if (visibility() != Visibility::VISIBLE) {
        return;
    }
    const layout::BoxRects box =
        layout::resolve_box(arranged_rect(), box_model());
    Painter bounded = painter.sub_painter(box.bordered);
    if (box.collapsed) {
        if (box.presentation == layout::CollapsePresentation::Dot) {
            bounded.write_text(box.bordered.origin, "\xc2\xb7", Style{});
        } else {
            paint_decoration(bounded);
        }
        painter.absorb_dropped(bounded.dropped_writes());
        return;
    }
    on_paint(bounded);
    if (clips_children()) {
        Painter children = bounded.sub_painter(content_rect());
        paint_children(children);
        bounded.absorb_dropped(children.dropped_writes());
    } else {
        paint_children(bounded);
    }
    painter.absorb_dropped(bounded.dropped_writes());
}

void Frame::on_paint(Painter& painter) const { paint_decoration(painter); }

void Frame::paint_decoration(Painter& painter) const {
    const Rect border =
        layout::resolve_box(arranged_rect(), box_model()).bordered;
    if (border.empty()) {
        return;
    }
    const style::GlyphSet ascii = style::GlyphSet::ascii();
    const style::GlyphSet* glyphs = &ascii;
    if (tree() != nullptr && tree()->style_engine() != nullptr) {
        glyphs = &tree()->style_engine()->glyphs();
    }
    const Style& border_style = resolved_part_style("border");
    const std::int32_t left = border.origin.x;
    const std::int32_t right = border.right() - 1;
    const std::int32_t top = border.origin.y;
    const std::int32_t bottom = border.bottom() - 1;

    for (std::int32_t x = left; x <= right; ++x) {
        const std::string& top_glyph = x == left    ? glyphs->top_left
                                       : x == right ? glyphs->top_right
                                                    : glyphs->horizontal;
        painter.write_text(Point{x, top}, top_glyph, border_style);
        if (bottom != top) {
            const std::string& bottom_glyph = x == left ? glyphs->bottom_left
                                              : x == right
                                                  ? glyphs->bottom_right
                                                  : glyphs->horizontal;
            painter.write_text(Point{x, bottom}, bottom_glyph, border_style);
        }
    }
    for (std::int32_t y = top + 1; y < bottom; ++y) {
        painter.write_text(Point{left, y}, glyphs->vertical, border_style);
        if (right != left) {
            painter.write_text(Point{right, y}, glyphs->vertical, border_style);
        }
    }

    const auto paint_caption = [&](std::string_view value, std::int32_t y,
                                   std::string_view part) {
        if (value.empty() || border.size.width < 4) {
            return;
        }
        const std::int32_t budget = border.size.width - 4;
        const std::string rendered = ellipsize(first_line(value), budget,
                                               layout::EllipsisPlacement::End);
        painter.write_text(Point{left + 1, y}, " " + rendered + " ",
                           resolved_part_style(part));
    };
    paint_caption(title_.get(), top, "title");
    if (bottom != top) {
        paint_caption(footer_.get(), bottom, "footer");
    }
}

// ---------------------------------------------------------------------------
// Tabs / view stack
// ---------------------------------------------------------------------------

Tabs::Tabs(WidgetConfig config)
    : ClippedContainer(std::move(config), "Tabs"),
      active_index_(&properties(), "active_index", [this] {
          PropertyDeclaration<std::int64_t> declaration;
          declaration.normalize = [this](std::int64_t value) {
              if (value < 0 ||
                  value >= static_cast<std::int64_t>(kMaxTabChildren)) {
                  throw PropertyError(
                      "tabs.active_index: expected an integer in [0, 4095]");
              }
              if (child_count() != 0 &&
                  static_cast<std::size_t>(value) >= child_count()) {
                  throw PropertyError(
                      "tabs.active_index: exceeds the current child count");
              }
              return value;
          };
          declaration.invalidation = InvalidationClass::Measure;
          declaration.config_eligible = true;
          return declaration;
      }()) {
    active_index_.add_observer(
        [this](std::int64_t previous, std::int64_t next) {
            switch_active(previous, next);
        });
}

std::size_t
Tabs::effective_active_index(std::int64_t requested) const noexcept {
    if (child_count() == 0) {
        return 0;
    }
    const std::size_t non_negative =
        requested < 0 ? 0 : static_cast<std::size_t>(requested);
    return std::min(non_negative, child_count() - 1);
}

bool Tabs::owns_presentation_target(const events::Node* target) const {
    if (target == nullptr && tree() != nullptr &&
        tree()->focus_manager() != nullptr) {
        target = tree()->focus_manager()->focused();
    }
    for (const events::Node* current = target; current != nullptr;
         current = current->parent_node()) {
        if (const auto* tabs = dynamic_cast<const Tabs*>(current)) {
            return tabs == this;
        }
    }
    return false;
}

void Tabs::synchronize_children() {
    if (child_count() == 0) {
        focus_history_.clear();
        policy_.active_index = 0;
        return;
    }
    policy_.active_index = effective_active_index(active_index_.get());
    for (std::size_t index = 0; index < child_count(); ++index) {
        child_widget(index)->set_visibility(index == policy_.active_index
                                                ? Visibility::VISIBLE
                                                : Visibility::HIDDEN);
    }
}

void Tabs::switch_active(std::int64_t previous, std::int64_t next) {
    if (child_count() == 0) {
        policy_.active_index = 0;
        return;
    }
    const std::size_t old_index = effective_active_index(previous);
    const std::size_t new_index = effective_active_index(next);
    policy_.active_index = new_index;
    Widget* old_child = child_widget(old_index);
    Widget* new_child = child_widget(new_index);

    focus::FocusManager* manager =
        tree() == nullptr ? nullptr : tree()->focus_manager();
    const events::Node* focused =
        manager == nullptr ? nullptr : manager->focused();
    const bool moving_focus = focused != nullptr && old_child != nullptr &&
                              events::within_subtree(*focused, *old_child);
    if (moving_focus) {
        focus_history_[std::string(old_child->id())] =
            std::string(focused->id());
    }

    // Reveal the target before moving focus so a switch never requests focus
    // into an effectively hidden subtree.
    new_child->set_visibility(Visibility::VISIBLE);
    if (moving_focus && manager != nullptr) {
        const events::Node* desired = nullptr;
        const auto history = focus_history_.find(std::string(new_child->id()));
        if (history != focus_history_.end() && tree() != nullptr) {
            Widget* remembered = tree()->find(history->second);
            if (remembered != nullptr &&
                events::within_subtree(*remembered, *new_child) &&
                manager->eligible_in(*remembered, *new_child)) {
                desired = remembered;
            }
        }
        if (desired == nullptr) {
            for (const events::Node* candidate : events::preorder(*new_child)) {
                if (manager->eligible_in(*candidate, *new_child)) {
                    desired = candidate;
                    break;
                }
            }
        }
        if (desired != nullptr) {
            manager->request_focus(*desired, "tabs-switch");
        }
    }

    for (std::size_t index = 0; index < child_count(); ++index) {
        if (index != new_index) {
            child_widget(index)->set_visibility(Visibility::HIDDEN);
        }
    }
}

bool Tabs::activate_next() {
    if (child_count() < 2) {
        return false;
    }
    set_active_index(
        static_cast<std::int64_t>((active_index() + 1) % child_count()));
    return true;
}

bool Tabs::activate_previous() {
    if (child_count() < 2) {
        return false;
    }
    set_active_index(static_cast<std::int64_t>(
        (active_index() + child_count() - 1) % child_count()));
    return true;
}

void Tabs::register_commands() {
    if (commands_ == nullptr) {
        return;
    }
    for (const auto& [command, title] :
         std::vector<std::pair<std::string, std::string>>{
             {"view.next", "Activate next view"},
             {"view.previous", "Activate previous view"}}) {
        if (!commands_->is_registered(command)) {
            commands_->register_command(command, title);
        }
    }
    const std::weak_ptr<int> guard = alive_;
    const auto enabled = [this, guard](
                             const commands::CommandContext& context) {
        return !guard.expired() && child_count() > 1 &&
               owns_presentation_target(context.target);
    };
    const auto disabled = [](const commands::CommandContext&) {
        return "active presentation scope does not contain multiple views";
    };
    command_handlers_.push_back(commands_->add_handler(
        "view.next", commands::HandlerTier::Application, "", enabled,
        [this, guard](const commands::CommandContext&) {
            if (guard.expired()) {
                return commands::CommandResult::failed(
                    "view stack was destroyed");
            }
            return activate_next()
                       ? commands::CommandResult::completed(
                             {{"active_index", active_index()}})
                       : commands::CommandResult::failed(
                             "view stack has fewer than two views");
        },
        disabled));
    command_handlers_.push_back(commands_->add_handler(
        "view.previous", commands::HandlerTier::Application, "", enabled,
        [this, guard](const commands::CommandContext&) {
            if (guard.expired()) {
                return commands::CommandResult::failed(
                    "view stack was destroyed");
            }
            return activate_previous()
                       ? commands::CommandResult::completed(
                             {{"active_index", active_index()}})
                       : commands::CommandResult::failed(
                             "view stack has fewer than two views");
        },
        disabled));
}

void Tabs::on_mount() {
    ClippedContainer::on_mount();
    commands_ = tree() == nullptr ? nullptr : tree()->command_registry();
    register_commands();
}

void Tabs::on_unmount() {
    ClippedContainer::on_unmount();
    detach_runtime_services();
}

void Tabs::detach_runtime_services() {
    if (commands_ != nullptr) {
        for (const std::uint64_t handler : command_handlers_) {
            (void)commands_->remove_handler(handler);
        }
    }
    command_handlers_.clear();
    commands_ = nullptr;
}

void Tabs::on_create() { synchronize_children(); }

void Tabs::on_children_changed() noexcept { synchronize_children(); }

Size Tabs::on_measure(layout::LayoutContext& ctx, Size available) {
    synchronize_children();
    return policy_.measure(ctx, *this, available);
}

void Tabs::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

// ---------------------------------------------------------------------------
// Split pane
// ---------------------------------------------------------------------------

SplitPane::SplitPane(WidgetConfig config, layout::Axis axis)
    : ClippedContainer(std::move(config), "SplitPane") {
    policy_.axis = axis;
    declare_persistence_field(PersistenceField{
        "weights", "array", nlohmann::json::array(), Sensitivity::Public, {}});
}

void SplitPane::set_axis(layout::Axis axis) {
    if (policy_.axis != axis) {
        policy_.axis = axis;
        dragging_divider_.reset();
        mark_invalidated(InvalidationClass::Measure);
    }
}

void SplitPane::set_weights(std::vector<std::int32_t> weights) {
    if (weights.size() > kMaxSplitChildren) {
        throw std::invalid_argument(
            "avui::widgets::SplitPane: at most 4096 weights are allowed");
    }
    for (const std::int32_t weight : weights) {
        if (weight < 1 || weight > layout::kMaxSplitWeight) {
            throw std::invalid_argument(
                "avui::widgets::SplitPane: weight must be in [1, 1000000]");
        }
    }
    if (policy_.weights != weights) {
        policy_.weights = std::move(weights);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void SplitPane::set_minima(std::vector<std::int32_t> minima) {
    if (minima.size() > kMaxSplitChildren) {
        throw std::invalid_argument(
            "avui::widgets::SplitPane: at most 4096 minima are allowed");
    }
    for (const std::int32_t minimum : minima) {
        if (minimum < 1 || minimum > layout::kMaxSplitMinimum) {
            throw std::invalid_argument(
                "avui::widgets::SplitPane: minimum must be in [1, 1000000]");
        }
    }
    if (policy_.minima != minima) {
        policy_.minima = std::move(minima);
        mark_invalidated(InvalidationClass::Measure);
    }
}

bool SplitPane::resize_divider(std::size_t divider_index, std::int32_t delta) {
    if (!policy_.resize_divider(divider_index, delta)) {
        return false;
    }
    mark_invalidated(InvalidationClass::Measure);
    return true;
}

nlohmann::json
SplitPane::capture_persistence_field(std::string_view key) const {
    if (key == "weights") {
        return policy_.weights;
    }
    return Widget::capture_persistence_field(key);
}

void SplitPane::restore_persistence_field(std::string_view key,
                                          const nlohmann::json& value) {
    if (key == "weights") {
        if (!value.is_array()) {
            throw WidgetError("split.persistence: weights must be an array");
        }
        std::vector<std::int32_t> weights;
        weights.reserve(value.size());
        for (const auto& item : value) {
            if (!item.is_number_integer()) {
                throw WidgetError(
                    "split.persistence: weights must contain integers");
            }
            weights.push_back(item.get<std::int32_t>());
        }
        set_weights(std::move(weights));
        return;
    }
    Widget::restore_persistence_field(key, value);
}

Size SplitPane::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void SplitPane::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

void SplitPane::on_paint(Painter& painter) const {
    const style::GlyphSet ascii = style::GlyphSet::ascii();
    const style::GlyphSet* glyphs = &ascii;
    if (tree() != nullptr && tree()->style_engine() != nullptr) {
        glyphs = &tree()->style_engine()->glyphs();
    }
    const Style& divider_style = resolved_part_style("divider");
    for (const Rect& divider : policy_.divider_rects()) {
        if (policy_.axis == layout::Axis::Horizontal) {
            for (std::int32_t y = divider.top(); y < divider.bottom(); ++y) {
                painter.write_text(Point{divider.left(), y}, glyphs->vertical,
                                   divider_style);
            }
        } else {
            for (std::int32_t x = divider.left(); x < divider.right(); ++x) {
                painter.write_text(Point{x, divider.top()}, glyphs->horizontal,
                                   divider_style);
            }
        }
    }
}

void SplitPane::register_input_handlers() {
    if (router_ == nullptr) {
        return;
    }
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.pressed", [this](events::EventContext& context) {
            const Point point{context.event().payload.value("x", 0),
                              context.event().payload.value("y", 0)};
            const auto& dividers = policy_.divider_rects();
            for (std::size_t index = 0; index < dividers.size(); ++index) {
                if (!dividers[index].contains(point)) {
                    continue;
                }
                dragging_divider_ = index;
                drag_start_coordinate_ =
                    policy_.axis == layout::Axis::Horizontal ? point.x
                                                             : point.y;
                context.mark_handled();
                return;
            }
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.moved", [this](events::EventContext& context) {
            if (!dragging_divider_.has_value()) {
                return;
            }
            const std::int32_t coordinate =
                policy_.axis == layout::Axis::Horizontal
                    ? context.event().payload.value("x", drag_start_coordinate_)
                    : context.event().payload.value("y",
                                                    drag_start_coordinate_);
            resize_divider(*dragging_divider_,
                           coordinate - drag_start_coordinate_);
            context.mark_handled();
        }));
    router_handlers_.push_back(router_->add_handler(
        *this, "input.mouse.released", [this](events::EventContext& context) {
            if (dragging_divider_.has_value()) {
                dragging_divider_.reset();
                context.mark_handled();
            }
        }));
}

void SplitPane::on_mount() {
    ClippedContainer::on_mount();
    router_ = tree() != nullptr ? tree()->router() : nullptr;
    register_input_handlers();
}

void SplitPane::on_unmount() {
    ClippedContainer::on_unmount();
    detach_runtime_services();
}

void SplitPane::detach_runtime_services() {
    if (router_ != nullptr) {
        if (router_->pointer_capture() == this) {
            router_->release_pointer_capture();
        }
        for (const std::uint64_t id : router_handlers_) {
            router_->remove_handler(id);
        }
    }
    router_handlers_.clear();
    router_ = nullptr;
    dragging_divider_.reset();
}

nlohmann::json SplitPane::inspect() const {
    nlohmann::json out = Widget::inspect();
    out["split"] = {{"axis", policy_.axis == layout::Axis::Horizontal
                                 ? "horizontal"
                                 : "vertical"},
                    {"weights", policy_.weights},
                    {"minima", policy_.minima},
                    {"extents", policy_.arranged_extents()}};
    nlohmann::json dividers = nlohmann::json::array();
    for (const Rect& divider : policy_.divider_rects()) {
        dividers.push_back({{"x", divider.origin.x},
                            {"y", divider.origin.y},
                            {"width", divider.size.width},
                            {"height", divider.size.height}});
    }
    out["split"]["dividers"] = std::move(dividers);
    return out;
}

// ---------------------------------------------------------------------------
// Dock
// ---------------------------------------------------------------------------

Dock::Dock(WidgetConfig config)
    : ClippedContainer(std::move(config), "Dock") {}

void Dock::set_edges(std::vector<layout::DockEdge> edges) {
    if (policy_.edges != edges) {
        policy_.edges = std::move(edges);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Dock::set_extents(std::vector<layout::Length> extents) {
    if (policy_.extents != extents) {
        policy_.extents = std::move(extents);
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Dock::set_edge(std::size_t child_index, layout::DockEdge edge) {
    if (child_index >= policy_.edges.size()) {
        policy_.edges.resize(child_index + 1, layout::DockEdge::Top);
    }
    if (policy_.edges[child_index] != edge) {
        policy_.edges[child_index] = edge;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void Dock::set_extent(std::size_t child_index, layout::Length extent) {
    if (child_index >= policy_.extents.size()) {
        policy_.extents.resize(child_index + 1, layout::Length::auto_());
    }
    if (policy_.extents[child_index] != extent) {
        policy_.extents[child_index] = extent;
        mark_invalidated(InvalidationClass::Measure);
    }
}

Size Dock::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void Dock::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

// ---------------------------------------------------------------------------
// Overlay
// ---------------------------------------------------------------------------

Overlay::Overlay(WidgetConfig config)
    : ClippedContainer(std::move(config), "Overlay") {}

void Overlay::set_placements(
    std::vector<layout::OverlayLayout::Placement> placements) {
    policy_.placements = std::move(placements);
    mark_invalidated(InvalidationClass::Arrange);
}

void Overlay::set_placement(std::size_t child_index, Point origin, Size size) {
    if (child_index >= policy_.placements.size()) {
        policy_.placements.resize(child_index + 1);
    }
    policy_.placements[child_index] =
        layout::OverlayLayout::Placement{origin, size};
    mark_invalidated(InvalidationClass::Arrange);
}

Size Overlay::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void Overlay::on_arrange(layout::LayoutContext& ctx, Rect) {
    policy_.arrange(ctx, *this, arranged_rect());
}

// ---------------------------------------------------------------------------
// ScrollView
// ---------------------------------------------------------------------------

ScrollView::ScrollView(WidgetConfig config)
    : ClippedContainer(std::move(config), "Scroll-view") {}

void ScrollView::set_scroll_axes(bool x, bool y) {
    if (policy_.scroll_x != x || policy_.scroll_y != y) {
        policy_.scroll_x = x;
        policy_.scroll_y = y;
        mark_invalidated(InvalidationClass::Measure);
    }
}

void ScrollView::scroll_to(std::int32_t x, std::int32_t y) {
    // The request is retained verbatim and re-applied at every arrange
    // against the fresh content extent; the policy's effective offset is
    // clamped (against the last known extent) for immediate readers.
    requested_offset_ = Point{x, y};
    policy_.set_offsets(x, y);
    mark_invalidated(InvalidationClass::Paint);
}

void ScrollView::scroll_by(std::int32_t dx, std::int32_t dy) {
    scroll_to(policy_.offset_x + dx, policy_.offset_y + dy);
}

Size ScrollView::on_measure(layout::LayoutContext& ctx, Size available) {
    return policy_.measure(ctx, *this, available);
}

void ScrollView::on_arrange(layout::LayoutContext& ctx, Rect) {
    // Re-apply the requested offset against the FRESH extent (a scroll
    // requested before the first arrange, or before a model growth, clamps
    // here — the request is never silently lost).
    // set_offsets() clamps against the previous extent, so assign the raw
    // request before arrange(); arrange refreshes the extent and performs
    // the authoritative clamp.
    policy_.offset_x = requested_offset_.x;
    policy_.offset_y = requested_offset_.y;
    policy_.arrange(ctx, *this, arranged_rect());
}

nlohmann::json ScrollView::inspect() const {
    nlohmann::json j = Widget::inspect();
    j["scroll"] = {{"offset_x", policy_.offset_x},
                   {"offset_y", policy_.offset_y},
                   {"viewport",
                    {{"width", policy_.viewport().width},
                     {"height", policy_.viewport().height}}},
                   {"content_extent",
                    {{"width", policy_.content_extent().width},
                     {"height", policy_.content_extent().height}}}};
    return j;
}

} // namespace avui::widgets
