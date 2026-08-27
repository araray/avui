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
// effective set and can never be shadowed or overridden.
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
};

// Optional context predicate (§5.6.6): a binding whose predicate evaluates
// false neither fires nor shadows.
using ContextPredicate = std::function<bool(const KeyContext&)>;

// One key binding. Exactly one of `command` / `action` is set: `command`
// dispatches the semantic command of §5.6.7 (the normal case), `action` is
// an inline handler escape hatch (returns true = handled).
struct KeyBinding {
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

    // Phase one of §5.6.6: the effective binding for `chord` in `ctx` — the
    // highest layer whose scope matches and whose predicate holds; lower
    // layers for the same key are shadowed. Emergency bindings are always
    // effective (checked first by the router, before any widget handler).
    const KeyBinding* effective(const input::KeyChord& chord,
                                const KeyContext& ctx) const;

    // The reserved emergency bindings (AVUI-EVT-009, §5.6.6): quit (Ctrl+Q
    // and F10) → `app.quit`; diagnostics dump (Ctrl+\) →
    // `app.diagnostics_dump`.
    static const std::vector<KeyBinding>& emergency_bindings();
    static bool is_emergency(const input::KeyChord& chord);

    const std::vector<KeyBinding>& bindings() const { return bindings_; }
    const std::vector<KeymapConflict>& conflicts() const { return conflicts_; }

  private:
    bool scope_matches(const KeyBinding& b, const KeyContext& ctx) const;

    std::vector<KeyBinding> bindings_; // excludes emergency (those live apart)
    std::vector<KeymapConflict> conflicts_;
};

} // namespace avui::commands
