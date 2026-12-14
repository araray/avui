// commands/keymap.hpp implementation (§5.6.6/§5.6.8, Table 5.10,
// AVUI-CMD-003/004, AVUI-EVT-009).
#include <avui/commands/keymap.hpp>

#include <algorithm>

namespace avui::commands {

const char* to_string(KeymapLayer layer) noexcept {
    switch (layer) {
    case KeymapLayer::Framework: return "framework";
    case KeymapLayer::Application: return "application";
    case KeymapLayer::View: return "view";
    case KeymapLayer::ModalScope: return "modal/scope";
    case KeymapLayer::Widget: return "widget";
    case KeymapLayer::UserOverride: return "user";
    }
    return "framework";
}

std::string KeymapConflict::message() const {
    return "keymap conflict (AVUI-CMD-004): chord '" + chord +
           "' bound twice "
           "in layer '" +
           to_string(layer) + "' scope '" + scope +
           "' (first: " + first_provenance + ", second: " + second_provenance +
           ")";
}

Keymap::Keymap() {
    const auto add_default = [this](input::KeyChord chord,
                                    std::string command) {
        KeyBinding binding;
        binding.layer = KeymapLayer::Framework;
        binding.chord = std::move(chord);
        binding.command = std::move(command);
        binding.provenance = "avui:default";
        (void)add_binding(std::move(binding));
    };
    add_default(input::make_chord("C", {"ctrl"}), "app.interrupt");
    add_default(input::make_chord("Q", {"ctrl"}), "app.quit");
    add_default(input::make_chord("\\", {"ctrl"}),
                "app.diagnostics_dump");
    add_default(input::make_chord("Z", {"ctrl"}), "app.suspend");
    add_default(input::make_chord("Tab", {}), "focus.next");
    add_default(input::make_chord("Tab", {"shift"}), "focus.previous");
    add_default(input::make_chord("Tab", {"ctrl"}), "view.next");
    add_default(input::make_chord("Tab", {"ctrl", "shift"}),
                "view.previous");
}

const std::vector<KeyBinding>& Keymap::emergency_bindings() {
    // Reserved semantic fallbacks (§5.6.6, AVUI-EVT-009 [DS:EVT-030]):
    // always present in the effective set, evaluated by the runtime before
    // any widget handler, never shadowed or overridden. The ordinary quit and
    // diagnostics chords remain rebindable defaults for AVUI-AGT-017.
    static const std::vector<KeyBinding> kEmergency = {
        KeyBinding{KeymapLayer::Framework, input::make_chord("F10"), "",
                   "app.quit", nullptr, nullptr, "avui:emergency"},
        KeyBinding{KeymapLayer::Framework, input::make_chord("F12"), "",
                   "app.diagnostics_dump", nullptr, nullptr,
                   "avui:emergency"},
    };
    return kEmergency;
}

bool Keymap::is_emergency(const input::KeyChord& chord) {
    for (const KeyBinding& b : emergency_bindings()) {
        if (b.chord == chord) {
            return true;
        }
    }
    return false;
}

std::optional<std::uint64_t>
Keymap::add_binding_tracked(KeyBinding binding) {
    if (is_emergency(binding.chord)) {
        return std::nullopt; // reserved: never shadowed (§5.6.6)
    }
    for (const KeyBinding& existing : bindings_) {
        if (existing.chord == binding.chord &&
            existing.layer == binding.layer &&
            existing.scope == binding.scope) {
            const bool mutually_exclusive =
                !existing.exclusive_dimension.empty() &&
                existing.exclusive_dimension == binding.exclusive_dimension &&
                existing.exclusive_value != binding.exclusive_value;
            if (mutually_exclusive) {
                continue;
            }
            conflicts_.push_back(KeymapConflict{
                binding.chord.canonical(), binding.layer, binding.scope,
                existing.provenance, binding.provenance});
            return std::nullopt; // first binding stays (AVUI-CMD-004)
        }
    }
    binding.registration_id = next_registration_id_++;
    const std::uint64_t id = binding.registration_id;
    bindings_.push_back(std::move(binding));
    return id;
}

bool Keymap::add_binding(KeyBinding binding) {
    return add_binding_tracked(std::move(binding)).has_value();
}

bool Keymap::remove_binding(std::uint64_t registration_id) {
    const auto found = std::find_if(
        bindings_.begin(), bindings_.end(), [registration_id](const auto& b) {
            return b.registration_id == registration_id;
        });
    if (found == bindings_.end()) {
        return false;
    }
    bindings_.erase(found);
    return true;
}

bool Keymap::scope_matches(const KeyBinding& b, const KeyContext& ctx) const {
    switch (b.layer) {
    case KeymapLayer::Framework:
    case KeymapLayer::Application:
    case KeymapLayer::UserOverride:
        // Interpretation: user overrides with an empty scope are global;
        // with a scope they follow the view/scope/widget matching below.
        if (b.scope.empty()) {
            return true;
        }
        break;
    case KeymapLayer::View:
    case KeymapLayer::ModalScope:
    case KeymapLayer::Widget: break;
    }
    switch (b.layer) {
    case KeymapLayer::View: return b.scope == ctx.view_id;
    case KeymapLayer::ModalScope: return b.scope == ctx.scope_id;
    case KeymapLayer::Widget: {
        // Matches when the scope names the focused widget or one of its
        // ancestors (the leaf→root chain of the §5.6.6 lookup order).
        for (const events::Node* n = ctx.focused; n != nullptr;
             n = n->parent_node()) {
            if (n->id() == b.scope) {
                return true;
            }
        }
        return false;
    }
    case KeymapLayer::UserOverride:
        // Scoped user override: match against view, scope, or widget chain.
        return b.scope == ctx.view_id || b.scope == ctx.scope_id || [&] {
            for (const events::Node* n = ctx.focused; n != nullptr;
                 n = n->parent_node()) {
                if (n->id() == b.scope) {
                    return true;
                }
            }
            return false;
        }();
    case KeymapLayer::Framework:
    case KeymapLayer::Application: return b.scope.empty();
    }
    return false;
}

const KeyBinding* Keymap::effective(const input::KeyChord& chord,
                                    const KeyContext& ctx) const {
    // Reserved emergency bindings are always effective (AVUI-EVT-009).
    for (const KeyBinding& b : emergency_bindings()) {
        if (b.chord == chord) {
            return &b;
        }
    }
    // Highest layer first (Table 5.10): user, widget, modal/scope, view,
    // application, framework. A non-matching predicate neither fires nor
    // shadows (§5.6.6 phase 1).
    static constexpr KeymapLayer high_to_low[] = {
        KeymapLayer::UserOverride, KeymapLayer::Widget,
        KeymapLayer::ModalScope,   KeymapLayer::View,
        KeymapLayer::Application,  KeymapLayer::Framework};
    for (const KeymapLayer layer : high_to_low) {
        // AVUI-FOC-009: while focus is trapped by a modal scope, layers
        // below ModalScope (view/application/framework) never contribute —
        // no binding falls through below the trapping scope.
        if (ctx.trapped && layer < KeymapLayer::ModalScope) {
            break;
        }
        for (const KeyBinding& b : bindings_) {
            if (b.layer != layer || !(b.chord == chord)) {
                continue;
            }
            if (!scope_matches(b, ctx)) {
                continue;
            }
            if (b.when && !b.when(ctx)) {
                continue; // neither fires nor shadows
            }
            return &b;
        }
    }
    return nullptr;
}

} // namespace avui::commands
