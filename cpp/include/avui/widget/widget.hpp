// AVUI Widget base — the common widget contract of file 05 §6.1
// (AVUI-WID-001…006), unifying the four stand-in interfaces of M0–M2 in one
// class: tags::TaggableNode (M2a), layout::LayoutNode (M2c), events::Node
// (M2d), and render::Paintable (M1b). The pipeline, style engine, layout
// engine, focus manager, and router all operate on a real Widget tree
// through those interfaces with no interface changes.
//
// Contract coverage (§6.1.1): stable identity with provenance
// (AVUI-DOM-006), tags with provenance (AVUI-TAG-002), orthogonal state
// dimensions (Table 3.7, AVUI-STA-001 — lifecycle gates observability),
// layout constraints (min/max + intrinsic measure), style role + named
// sub-targets, the UNMOUNTED→MOUNTED→DISPOSING→DISPOSED lifecycle FSM with
// the nine hooks of Table 6.1 (AVUI-WID-003; queue-dispatched via the
// WidgetTree), typed events through the runtime emitter, deterministic
// paint through the bounded Painter only (AVUI-REN-004/006, AVUI-BCK-005),
// read-only inspection (AVUI-WID-005), and opt-in declared persistence
// fields (AVUI-WID-006; snapshot mechanics in file 13).
//
// Interpretation decisions (recorded in AGENTS_CONTEXT.md):
//   - C++ cannot virtual-dispatch from the base constructor, so on_create
//     is invoked exactly once by the framework at the first touchpoint
//     (WidgetTree::mount / ensure_created), immediately after construction
//     and before insertion — the "construction completes" edge of Table 6.1.
//   - on_dispose is synchronous and bounded (Table 6.1) and therefore runs
//     inline; the other eight hooks are dispatched on the runtime queue.
//   - The widget's style role is carried as a bare tag assigned with
//     Provenance::Code, so `.class` style selectors and tag queries match
//     it through the existing machinery (file 08 §9.5.1).
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include <nlohmann/json.hpp>

#include <avui/core/address.hpp>
#include <avui/core/error.hpp>
#include <avui/core/persistence.hpp>
#include <avui/core/state.hpp>
#include <avui/events/node.hpp>
#include <avui/layout/node.hpp>
#include <avui/layout/units.hpp>
#include <avui/render/pipeline.hpp>
#include <avui/tags/predicate.hpp>
#include <avui/tags/tag.hpp>
#include <avui/widget/property.hpp>

namespace avui {

class Scope;
class Widget;
class WidgetTree;
namespace style {
struct CompiledTheme;
}

// Typed widget-contract error (AVUI-WID-003 illegal lifecycle transitions,
// multi-mount, AVUI-WID-004 interaction-dimension violations).
class WidgetError : public Error {
public:
  explicit WidgetError(std::string message)
      : Error(std::move(message), [&] {
            Error::Options options;
            options.code = "runtime.widget_error";
            options.scope = ErrorScope::Widget;
            options.remediation = "Correct the widget identity, state, or tree operation.";
            return options;
        }()) {}

protected:
  explicit WidgetError(std::string message, const Error::Options &options)
      : Error(std::move(message), options) {}
};

// Duplicate-ID construction error (AVUI-DOM-006): names both claimants and
// their provenance.
class DuplicateIdError : public WidgetError {
  public:
    DuplicateIdError(std::string id, std::string existing_provenance,
                     std::string incoming_provenance);

    const std::string& duplicate_id() const noexcept { return id_; }
    const std::string& existing_provenance() const noexcept {
        return existing_provenance_;
    }
    const std::string& incoming_provenance() const noexcept {
        return incoming_provenance_;
    }

  private:
    std::string id_;
    std::string existing_provenance_;
    std::string incoming_provenance_;
};

// Construction-time widget configuration.
struct WidgetConfig {
    std::string id; // stable ID, unique per Application (AVUI-DOM-006)
    tags::Provenance id_provenance = tags::Provenance::Code;
    // Registered external type spelling (e.g. "Label"); default "Widget".
    // Independent of the C++ class name (AVUI-WID-002).
    std::string type_name = "Widget";
    // Semantic style role (§6.1.1 item 4); carried as a bare tag with
    // Provenance::Code. Empty defaults to the lowercased type name.
    std::string style_role;
    std::vector<tags::TagAssignment> tags; // additional initial tags
    bool focusable = false;                // widget-type focus policy (FOC-002)
    std::int32_t tab_index = 0;            // traversal hint (AVUI-FOC-003)
    std::string activation_command;        // AVUI-EVT-012 convergence command
    // Layout constraints (§6.1.1 item 3): clamp the intrinsic measurement.
    Size min_size{0, 0};
    Size max_size{layout::kMaxCellsValue, layout::kMaxCellsValue};
    // Config source location for inspection records (AVUI-LAY-010; the
    // source-span model is TODO(spec file 12)).
    std::string source_location;
};

class Widget : public tags::TaggableNode,
               public layout::LayoutNode,
               public events::Node,
               public render::Paintable {
  public:
    explicit Widget(WidgetConfig config);
    ~Widget() override; // purges tree indexes defensively if still mounted

    Widget(const Widget&) = delete;
    Widget& operator=(const Widget&) = delete;

    // --- identity (§6.1.1 item 1) ---
    std::string_view id() const override { return id_; }
    std::string_view type_name() const override { return type_name_; }
    tags::Provenance id_provenance() const noexcept { return id_provenance_; }

    // --- tags with provenance (AVUI-TAG-002/005) ---
    const std::vector<tags::TagAssignment>& tag_assignments() const override {
        return tags_;
    }
    // Transactional with the tag index when mounted (AVUI-TAG-013): the
    // assignment and the index update apply in one runtime-queue step.
    // Throws tags::TagError on grammar/namespace violations.
    void assign_tag(tags::Tag tag, tags::Provenance provenance);
    void assign_tag(std::string_view raw, tags::Provenance provenance) {
        assign_tag(tags::Tag::parse(raw), provenance);
    }
    bool unassign_tag(const tags::Tag& tag, tags::Provenance provenance);

    // Optional derived-tag capability (AVUI-TAG-006). The normalized tag is
    // the registered derivation name. Every dependency names a reactive
    // property on this widget; the predicate is evaluated once at
    // registration and thereafter only when one of those properties changes.
    // Derived tags are read-only through assign_tag()/unassign_tag().
    void
    register_derived_tag(tags::Tag tag, tags::Provenance provenance,
                         std::vector<std::string> dependencies,
                         std::function<bool(const nlohmann::json&)> derivation);
    void register_derived_tag(
        std::string_view raw, tags::Provenance provenance,
        std::vector<std::string> dependencies,
        std::function<bool(const nlohmann::json&)> derivation) {
        register_derived_tag(tags::Tag::parse(raw), provenance,
                             std::move(dependencies), std::move(derivation));
    }
    bool is_derived_tag(const tags::Tag& tag) const noexcept;

    // --- orthogonal state dimensions (Table 3.7, AVUI-STA-001) ---
    Lifecycle lifecycle() const noexcept { return lifecycle_; }
    Visibility visibility() const override { return visibility_; }
    Enablement enablement() const override { return enablement_; }
    Availability availability() const override { return availability_; }
    // Dimension setters mark invalidation, notify the style engine
    // (pseudo-state projections) and fire the Table 6.1 visibility-edge
    // hooks; they never draw (AVUI-STA-003).
    void set_visibility(Visibility v);
    void set_enablement(Enablement e);
    void set_availability(Availability a);
    // Closed pseudo-state projection (file 04 §5.5.1) over the dimensions;
    // matching only, no new state storage (AVUI-STA-001).
    bool pseudo_state(std::string_view name) const override;

    // Interaction dimensions (AVUI-WID-004): zero or more named per-type
    // dimensions, each holding exactly one of its declared values; values
    // outside the declared set are rejected at validation time.
    void declare_interaction_dimension(std::string name,
                                       std::vector<std::string> values,
                                       std::string initial);
    bool set_interaction(std::string_view dimension, std::string_view value);
    // nullptr when the dimension is not declared.
    const std::string* interaction(std::string_view dimension) const;
    const std::map<std::string,
                   std::pair<std::vector<std::string>, std::string>>&
    interaction_dimensions() const {
        return interactions_;
    }

    // --- tree links (exactly one parent; document order = preorder) ---
    Widget* parent_widget() const noexcept { return parent_; }
    const tags::TaggableNode* parent() const override { return parent_; }
    const events::Node* parent_node() const override { return parent_; }
    std::size_t child_count() const override { return children_.size(); }
    Widget* child_widget(std::size_t index) const {
        return index < children_.size() ? children_[index].get() : nullptr;
    }
    layout::LayoutNode* child(std::size_t index) override {
        return child_widget(index);
    }
    const tags::TaggableNode* child(std::size_t index) const override {
        return child_widget(index);
    }
    const events::Node* child_node(std::size_t index) const override {
        return child_widget(index);
    }
    // Structural path for diagnostics (file 02 §3.3.1 item 3; AVUI-DOM-007):
    // NEVER a stable reference — changes under re-layout and reparenting.
    std::string structural_path() const;

    // Pre-mount subtree assembly. Structural mutation of a MOUNTED widget
    // goes through WidgetTree::mount/unmount/reparent (AVUI-REN-009
    // discipline); throws WidgetError when mounted.
    Widget& add_child(std::unique_ptr<Widget> child);

    // --- layout (LayoutNode; §6.1.1 item 3) ---
    Size measure(layout::LayoutContext& ctx, Size available) override;
    void arrange(layout::LayoutContext& ctx, Rect frame) override;
    // Legacy Paintable overloads (the M1b unwired path); forward to the
    // LayoutNode overloads with a scratch context.
    Size measure(Size available) override;
    void arrange(Rect final_rect) override;
    Size measured_size() const override { return measured_; }
    Rect arranged_rect() const override { return frame_; }
    const layout::BoxModel& box_model() const override { return box_; }
    void set_box_model(layout::BoxModel box);
    Rect content_rect() const noexcept { return content_; }
    bool collapsed() const override { return collapsed_; }
    std::string_view source_location() const override {
        return source_location_;
    }
    // Paintable dual-interface hooks: the Widget implements all three
    // interfaces directly (the M1b stand-in contract, now satisfied).
    tags::TaggableNode* taggable_node() override { return this; }
    layout::LayoutNode* layout_node() override { return this; }
    // A mounted root resolves the focused descendant's local request, so a
    // nested editor can own the one effective terminal cursor (AVUI-REN-014).
    std::optional<Cursor> cursor_request() const override;

    // --- paint (§6.1.1 item 7; AVUI-REN-004/005/006) ---
    // Paints self (on_paint) through the bordered box and children through
    // the content rect intersected with every ancestor clip. HIDDEN/COLLAPSED
    // subtrees are not painted (Table 3.7). Every nested drop is folded into
    // the root Painter's frame metrics (AVUI-REN-004).
    void paint(Painter& painter) const override;

    // --- events::Node surface (§6.1.1 item 6) ---
    bool mounted() const override { return lifecycle_ == Lifecycle::MOUNTED; }
    bool focusable() const override { return focusable_; }
    void set_focusable(bool v);
    std::int32_t tab_index() const override { return tab_index_; }
    void set_tab_index(std::int32_t v) { tab_index_ = v; }
    Rect frame_rect() const override { return frame_; }
    bool clips_children() const override { return clips_children_; }
    bool set_clips_children(bool clips);
    std::string address() const override;
    std::string_view activation_command() const override {
        return activation_command_;
    }
    void set_pointer_hovered(bool hovered) const override;

    // --- style role + sub-targets (§6.1.1 item 4) ---
    std::string_view style_role() const noexcept { return style_role_; }
    // Named style sub-targets (header, cursor row, selection, …).
    virtual std::vector<std::string> style_parts() const { return {}; }
    // Instance style (fixed-chain tier 5, AVUI-STY-003).
    void set_instance_style(Style style);
    void clear_instance_style();
    const Style* instance_style() const override {
        return instance_style_ ? &*instance_style_ : nullptr;
    }
    // Freshness projection for the stale state overlay (file 06 §7.6.5);
    // driven by the presentation machine of DataWidget (M3a) and providers
    // (M3b). A projection only — no new state storage (AVUI-STY-002).
    bool stale() const override { return stale_projection_; }
    // The frozen resolved style for this widget from the style engine's
    // stage-2 cache (AVUI-STY-003); a default Style when unwired.
    const Style& resolved_style() const;
    // Resolved style for a named sub-target (§6.1.1 item 4 style parts,
    // e.g. "cursor", "selection"); the base resolved style when no style
    // engine is wired or the part carries no rule.
    const Style& resolved_part_style(std::string_view part) const;

    // --- theme scopes (AVUI-STY-012; file 11 §F6) ---
    // Pin this widget's subtree to an alternate theme (a null theme
    // releases the scope). Writer-only while mounted; unmounted widgets
    // record the choice and WidgetTree materializes it at mount. The
    // shared pointer is the scope's identity: re-pinning the same theme
    // object is a no-op returning false.
    bool set_theme_scope(std::shared_ptr<const style::CompiledTheme> theme);
    // The widget's own scope choice, registered or pending (STY-012).
    const std::shared_ptr<const style::CompiledTheme>& theme_scope() const {
        return theme_scope_;
    }

    // --- inspection (AVUI-WID-005): read-only, never invalidates ---
    virtual nlohmann::json inspect() const;

    // --- declared persistence fields (AVUI-WID-006) ---
    // Declaration mechanism; capture/restore is owned by the file-13
    // `avui.snapshot/v1` persistence layer.
    void declare_persistence_field(PersistenceField field);
    const std::vector<PersistenceField>& persistence_fields() const {
        return persistence_fields_;
    }
    // Runtime adapter used by declarative snapshot capture/restore. The base
    // implementation covers fields backed by a same-named reactive property;
    // widgets with compound state override these two methods.
    virtual nlohmann::json
    capture_persistence_field(std::string_view key) const;
    virtual void restore_persistence_field(std::string_view key,
                                           const nlohmann::json& value);

    // --- typed events (§6.1.1 item 6) ---
    // Emits a normalized event through the tree's EventEmitter (Schema 5.3,
    // target = this widget's avui:// address). False when unmounted or no
    // emitter is wired (counted, never silently lost).
    bool emit_event(std::string type, nlohmann::json payload = nullptr);
    std::uint64_t dropped_events() const noexcept { return dropped_events_; }

    // --- reactive properties (AVUI-STA-003) ---
    PropertyCoordinator& properties() noexcept { return property_host_; }
    const PropertyCoordinator& properties() const noexcept {
        return property_host_;
    }
    // Invalidation routing (AVUI-STA-003): marks, never draws. Public in
    // Python (avui.widget.Widget.mark_invalidated), so writers outside
    // avui may mark damage without reaching into the tree service.
    void mark_invalidated(InvalidationClass ic);

    // --- lifecycle hooks (Table 6.1, AVUI-WID-003) ---
    // on_create and on_dispose run synchronously; the rest are dispatched
    // on the runtime queue by the WidgetTree. No hook draws, writes to the
    // terminal, or mutates another widget's render state off-queue.
    virtual void on_create() {}  // construction complete, before insertion
    virtual void on_mount() {}   // entering MOUNTED
    virtual void on_ready() {}   // first frame laid out + painted (once/mount)
    virtual void on_show() {}    // effective-visibility edge → visible
    virtual void on_hide() {}    // effective-visibility edge → hidden
    virtual void on_suspend() {} // managed application suspension
    virtual void on_resume() {}  // resume from suspension
    virtual void on_unmount() {} // entering DISPOSING; cancels the scope
    virtual void on_dispose() {} // entering DISPOSED; non-runtime release only
    // Synchronous runtime-preference edge on the single writer. Animated
    // widgets use it only to arm/disarm visual timers (AVUI-TXT-007).
    virtual void on_reduced_motion_changed(bool) {}

    // Pre-mount subtree assembly notification. Containers whose semantics
    // project child state (for example Tabs visibility) can synchronize when
    // Widget::add_child changes their owned child list without doing that
    // work as a normal measurement side effect. Implementations must not
    // mutate child ownership from this callback.
    virtual void on_children_changed() noexcept {}

    // Hooks queued after on_unmount are dropped and counted (Table 6.1).
    std::uint64_t dropped_hooks() const noexcept { return dropped_hooks_; }

    // The widget scope (file 03 §4.4.2) this widget's tasks/subscriptions
    // belong to; nullptr until mounted (and when the tree has no scope).
    Scope* widget_scope() const noexcept { return scope_; }
    // The owning tree (nullptr until mounted); widgets reach the scheduler,
    // command-registry, and router services of WidgetTree::Config through it
    // (M3e animation/activation wiring).
    WidgetTree* tree() const noexcept { return tree_; }

    // on_measure/on_arrange are the LayoutNode extension points: pure and
    // idempotent (AVUI-REN-006), in display cells. Default: zero intrinsic.
    virtual Size on_measure(layout::LayoutContext& ctx, Size available);
    // Called with the resolved content rect (frame minus box model).
    // Default: leaf — children are not re-arranged (containers override;
    // the core-1.0 policy containers land in M3e).
    virtual void on_arrange(layout::LayoutContext& ctx, Rect content);
    // The paint extension point; bounded Painter only (AVUI-REN-004).
    virtual void on_paint(Painter& painter) const;
    // Focus-local cursor request. Editors return a viewport-clipped cursor;
    // Widget::cursor_request ignores it unless this widget is focused.
    virtual std::optional<Cursor> on_cursor_request() const {
        return std::nullopt;
    }

  protected:
    // Destroy the children immediately. For composite widgets whose child
    // panes subscribe to models held as DERIVED-class members: members are
    // destroyed before the base destroys children_, so without this the
    // panes' destructors run after those models are freed (latent on
    // POSIX, fatal under MSVC's poisoned debug heap — 2026-09-30
    // Windows bring-up).
    void destroy_children() noexcept { children_.clear(); }
    // Child painting extension point. Widget::paint has already selected the
    // content-rect or bordered-box surface according to clips_children().
    virtual void paint_children(Painter& painter) const;
    // Freshness projection setter for the DataWidget presentation machine.
    void set_stale_projection(bool v);
    // Animation-tick damage confined to the content rect (AVUI-WID-012).
    void mark_content_paint_invalidated();

  private:
    friend class WidgetTree;

    // The queue-dispatched hooks of Table 6.1 (on_create/on_dispose are
    // synchronous and never go through this path).
    enum class HookKind : std::uint8_t {
        Mount,
        Ready,
        Show,
        Hide,
        Suspend,
        Resume,
        Unmount,
    };

    // Liveness token guarding queued hook lambdas against use-after-free:
    // queued hooks capture a weak_ptr and fire only while the widget lives.
    struct AliveToken {};

    void ensure_created();        // on_create exactly once (see header note)
    void run_hook(HookKind kind); // the dispatch target (token-guarded)
    void attach_tree(WidgetTree* tree);
    void detach_tree();

    struct DerivedTagEntry {
        tags::Tag tag;
        tags::Provenance provenance;
        std::vector<std::string> dependencies;
        std::function<bool(const nlohmann::json&)> derivation;
        std::uint64_t evaluations = 0;
        std::uint64_t failures = 0;
        std::string last_error;
        bool active = false;
    };
    void handle_property_invalidation(InvalidationClass invalidation,
                                      const PropertyBase& property);
    void recompute_derived_tag(std::string_view normalized_tag);
    bool evaluate_derived_tag(const DerivedTagEntry& entry) const;
    void apply_derived_tag(std::size_t index, bool active);

    std::string id_;
    tags::Provenance id_provenance_;
    std::string type_name_;
    std::string style_role_;
    std::vector<tags::TagAssignment> tags_;
    std::vector<DerivedTagEntry> derived_tags_;

    Lifecycle lifecycle_ = Lifecycle::UNMOUNTED;
    bool created_ = false;
    bool ready_fired_ = false;
    Visibility visibility_ = Visibility::VISIBLE;
    Enablement enablement_ = Enablement::ENABLED;
    Availability availability_ = Availability::AVAILABLE;
    mutable bool pointer_hovered_ = false; // router-owned `:hover` projection
    std::map<std::string, std::pair<std::vector<std::string>, std::string>>
        interactions_; // name → (declared values, current)

    Widget* parent_ = nullptr;
    std::vector<std::unique_ptr<Widget>> children_;
    WidgetTree* tree_ = nullptr;
    std::string address_scope_prefix_;
    Scope* scope_ = nullptr;
    std::shared_ptr<AliveToken> alive_ = std::make_shared<AliveToken>();

    layout::BoxModel box_{};
    Size min_size_{0, 0};
    Size max_size_{layout::kMaxCellsValue, layout::kMaxCellsValue};
    Size measured_{};
    Rect frame_{};
    Rect content_{};
    bool collapsed_ = false;
    layout::CollapsePresentation collapse_presentation_ =
        layout::CollapsePresentation::None;
    std::string source_location_;

    bool focusable_ = false;
    std::int32_t tab_index_ = 0;
    bool clips_children_ = true;
    std::string activation_command_;
    std::optional<Style> instance_style_;
    bool stale_projection_ = false;
    std::shared_ptr<const style::CompiledTheme> theme_scope_;

    PropertyCoordinator property_host_;
    std::vector<PersistenceField> persistence_fields_;
    std::uint64_t dropped_hooks_ = 0;
    std::uint64_t dropped_events_ = 0;
};

} // namespace avui
