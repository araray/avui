// AVUI keymap layers and precedence (§5.6.8, Table 5.10, AVUI-CMD-003/004)
// and the phase-one effective-set computation of the two-phase key
// resolution rule (§5.6.6, AVUI-EVT-006).
//
// Phase one: for each key, the highest Table 5.10 layer whose scope matches
// the current focus context and whose optional context predicate evaluates
// true contributes the binding; that binding shadows all lower-layer
// bindings for the same key in the same scope. A higher-layer binding whose
// context predicate evaluates false neither fires nor shadows. The reserved
// emergency bindings (§5.6.6, AVUI-EVT-009) are always present in the
// effective set and can never be shadowed or overridden. While a modal
// scope is topmost and focus is trapped (AVUI-FOC-009), layers below
// ModalScope neither fire nor shadow.
//
// Phase two (routing over the effective set) lives in avui::events::Router.
//
// Backend-neutral: no terminal I/O (AVUI-BCK-005).
#pragma once

#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <avui/events/node.hpp>
#include <avui/input/keys.hpp>

namespace avui::commands {

// Table 5.10 layers, low → high precedence.
enum class KeymapLayer : std::uint8_t {
    Framework,    // navigation/editing defaults
    Application,  // app-wide commands (app.quit, app.suspend)
    View,         // view switching, view-local commands
    ModalScope,   // dialog dismiss/confirm, menu navigation
    Widget,       // text editing keys, list navigation
    UserOverride, // deployment/user configuration (highest)
};

const char* to_string(KeymapLayer layer) noexcept;

// The focus context the effective set is computed against (§5.6.6 phase 1).
struct KeyContext {
    std::string_view view_id;              // active view ("" when unknown)
    std::string_view scope_id;             // active focus scope ("" when none)
    const events::Node* focused = nullptr; // focused widget, if any
    // AVUI-FOC-009: focus is trapped by a topmost modal scope — layers
    // below ModalScope neither fire nor shadow while true.
    bool trapped = false;
};

// Optional context predicate (§5.6.6): a binding whose predicate evaluates
// false neither fires nor shadows.
using ContextPredicate = std::function<bool(const KeyContext&)>;

// One key binding. Exactly one of `command` / `action` is set: `command`
// dispatches the semantic command of §5.6.7 (the normal case), `action` is
// an inline handler escape hatch (returns true = handled).
struct KeyBinding {
    KeyBinding() = default;
    KeyBinding(KeymapLayer layer_value, input::KeyChord chord_value,
               std::string scope_value, std::string command_value,
               std::function<bool(const KeyContext&)> action_value,
               ContextPredicate when_value, std::string provenance_value)
        : layer(layer_value), chord(std::move(chord_value)),
          scope(std::move(scope_value)), command(std::move(command_value)),
          action(std::move(action_value)), when(std::move(when_value)),
          provenance(std::move(provenance_value)) {}

    KeymapLayer layer = KeymapLayer::Application;
    input::KeyChord chord;
    // Scope of effect: empty for framework/application layers; a view ID for
    // View, a focus-scope ID for ModalScope, a widget ID (matched against
    // the focused widget's ancestor chain) for Widget.
    std::string scope;
    std::string command; // semantic command ID (§5.6.7), may be empty
    std::function<bool(const KeyContext&)> action; // inline, may be null
    ContextPredicate when;                         // may be null
    std::string provenance; // config/code source, for AVUI-CMD-004 errors
    // A compiler may prove two simple state predicates mutually exclusive.
    // The pair is diagnostic metadata only; arbitrary distinct selectors are
    // still conservatively overlapping (AVUI-CMD-004).
    std::string exclusive_dimension;
    std::string exclusive_value;
    std::uint64_t registration_id = 0; // assigned by Keymap
};

// AVUI-CMD-004 configuration error: two bindings for the same key in the
// same layer and scope, naming both sources and their provenance.
struct KeymapConflict {
    std::string chord; // canonical spelling
    KeymapLayer layer = KeymapLayer::Application;
    std::string scope;
    std::string first_provenance;
    std::string second_provenance;

    std::string message() const;
};

class Keymap {
  public:
    Keymap();

    // Adds a binding. Returns false and records a KeymapConflict when the
    // same chord is already bound in the same layer and scope (AVUI-CMD-004;
    // the first binding stays). Attempts to bind a reserved emergency chord
    // (§5.6.6) are rejected without a conflict entry — they can never shadow
    // or override (AVUI-EVT-009).
    bool add_binding(KeyBinding binding);
    // Tracked variant used by live declarative graphs so reload/teardown can
    // remove exactly their bindings without disturbing framework/widget
    // defaults already present in the Keymap.
    std::optional<std::uint64_t> add_binding_tracked(KeyBinding binding);
    bool remove_binding(std::uint64_t registration_id);

    // Phase one of §5.6.6: the effective binding for `chord` in `ctx` — the
    // highest layer whose scope matches and whose predicate holds; lower
    // layers for the same key are shadowed. Emergency bindings are always
    // effective (checked first by the router, before any widget handler).
    // While `ctx.trapped` (AVUI-FOC-009), layers below ModalScope
    // neither fire nor shadow.
    const KeyBinding* effective(const input::KeyChord& chord,
                                const KeyContext& ctx) const;

    // The reserved emergency fallbacks (AVUI-EVT-009, §5.6.6): F10 →
    // `app.quit`, F12 → `app.diagnostics_dump`. Their ordinary Ctrl+Q and
    // Ctrl+\ defaults remain keymap bindings so the staged agent profile can
    // rebind every Table 10.8 chord (AVUI-AGT-017) while the semantic
    // emergency capabilities stay reachable ahead of widget handlers.
    static const std::vector<KeyBinding>& emergency_bindings();
    static bool is_emergency(const input::KeyChord& chord);

    const std::vector<KeyBinding>& bindings() const { return bindings_; }
    const std::vector<KeymapConflict>& conflicts() const { return conflicts_; }

  private:
    bool scope_matches(const KeyBinding& b, const KeyContext& ctx) const;

    std::vector<KeyBinding> bindings_; // excludes emergency (those live apart)
    std::vector<KeymapConflict> conflicts_;
    std::uint64_t next_registration_id_ = 1;
};

} // namespace avui::commands
