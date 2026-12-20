# Keyboard, focus, and input

[![One command, several ways in](../assets/diagrams/input.svg)](../assets/diagrams/input.png)

How AVUI turns raw terminal bytes into commands and focus movement —
the chord grammar, the binding layers, focus traversal, pointer input,
and the reserved emergency chords. See the AC-05 pack for acceptance scenarios.

## The input pipeline

Terminal bytes are read by the backend (ANSI/VT parser on POSIX,
Windows VT or legacy console paths on Windows), normalized into typed
`input.*` events (`input.key.pressed`, `input.text`,
`input.paste`, `input.pointer.*`, plus the backend event `view.resized`), and routed through
the event router to the focused widget's handler chain
(capture → target → bubble).

Key events carry a **canonical chord name** — `Tab`, `Shift+Tab`,
`Ctrl+X`, `Alt+Enter`, `F10`, `PageDown` — never raw escape sequences.
The chord grammar is closed: a chord is zero or more modifiers
(`Ctrl`, `Alt`, `Shift`, `Meta`) plus one key name from the named-key
table. Applications bind and match chords by name.

## Binding layers

Key resolution follows the Table 5.10 layer order; the highest layer
whose scope matches and whose optional context predicate is true
contributes the binding, and it shadows lower layers for the same
chord in the same scope:

| Layer | Typical owner | Example |
|---|---|---|
| User overrides | application config | rebinding `Ctrl+X` per user preference |
| Widget | a widget's own keys | `Enter` activates a button |
| Modal / scope | a dialog trap | `Esc` dismisses |
| View | the active view | view-local navigation |
| Application | the app | app-global shortcuts |
| Framework defaults | AVUI | the table below |

A higher-layer binding whose context predicate evaluates false neither
fires nor shadows — the next matching lower layer stays effective.

## Framework default bindings

Shadowable (any higher layer may rebind them):

| Chord | Command |
|---|---|
| `Ctrl+C` | `app.interrupt` |
| `Ctrl+Q` | `app.quit` |
| `Ctrl+\` | `app.diagnostics_dump` |
| `Ctrl+Z` | `app.suspend` |
| `Tab` | `focus.next` |
| `Shift+Tab` | `focus.previous` |
| `Ctrl+Tab` | `view.next` |
| `Ctrl+Shift+Tab` | `view.previous` |

`focus.next` / `focus.previous` move focus to the next or previous
focusable widget **in traversal order** (see below) — framework-wide,
no per-surface wiring required. User bindings shadow them per the
layer rules.

## Reserved emergency chords (not shadowable)

Per ADR-0009 (owner decision, 2026-09-29) and AVUI-EVT-009: **F10**
quits the application (`app.quit`) and **F12** opens the diagnostics
overlay (`app.diagnostics_dump`). Both are always present in the
effective set — no layer can shadow or override them — and are
evaluated by the runtime before any widget handler, so they remain
available even when a widget misbehaves.

`Ctrl+Q` (quit) and `Ctrl+\` (diagnostics) are ordinary rebindable
framework defaults for the same commands, not reserved chords; user
layers may shadow them.

The force-quit confirmation is not a reserved chord — it belongs to
the interrupt controller's double-press flow. A first press of the
interrupt chord cancels the foreground scope (pending approvals are
withdrawn; with nothing to interrupt it only shows the idle hint,
"nothing to interrupt; press again within 1 s to force-quit"); a
second press within the double-press window (default 1000 ms) opens
the `app.force_quit_confirmation` dialog with the exact ratified
prompt text. The interrupt chord is `Ctrl+C` (`app.interrupt`) by
framework default.

In the agent/REPL profile, `Ctrl+C` keeps that role and `Ctrl+\` is
additionally bound — an ordinary, shadowable application-layer
binding — directly to `app.force_quit_confirmation`, so one
`Ctrl+\` press opens the confirmation without the double press. F12
has no force-quit role.

## Focus traversal

Focusable widgets participate in **traversal order**: explicit
`tab_index` values ascending first, then declaration order (preorder)
for widgets without an explicit index. `Tab`/`Shift+Tab` walk this
order with wrap-around in both directions.

**Relocation** (AVUI-FOC-004, owner decision "traversal"): when the
focused widget loses eligibility (disabled, hidden, unmounted), focus
relocates to the next eligible widget in traversal order, wrapping to
the first — the same order `Tab` walks. Declaration preorder is not
the anchor; a mixed-index tree relocates along the tab order.

Focus scopes stack: a modal dialog pushes a scope that traps focus
inside it (`Esc` dismisses; Tab stays confined), and popping the scope
restores the remembered target. The full trap state machine
(TRAPPING → TRAPPED → RESTORING → UNTRAPPED) is asserted by the
acceptance packs in both runtimes.

## Pointer input

Pointer events arrive as normalized `input.pointer.pressed/released/
moved` with cell coordinates (and SGR mouse modes negotiated by the
backend where supported). Pointer focus precedes activation: a press
moves focus to the target widget first, then activation
(`widget.activate`) fires exactly once per interaction — stray
releases, drag-offs, and key-repeat are suppressed. Misbehaving widget
handlers are contained as `widget.error` events and never propagate
into the dispatcher.

## Text, paste, and resize

`input.text` carries committed text (IME-aware); `input.paste` carries
bracketed-paste payloads, bounded by the configured limits;
`input.resize` carries the new geometry after the 120 ms coalescing
window — a resize storm settles into exactly one `view.resized` with
the final geometry and one correct settle frame.

## Binding your own keys

Declaratively (any `avui.app/v1` document):

```yaml
keymaps:
  - {key: Ctrl+P, command: "palette:open"}
  - {key: Ctrl+K, command: "search:clear"}
```

In code (Python):

```python
app.commands.register_command("app.refresh", "Refresh data")

def refresh(context):
    ...
    return CommandResult.completed()

app.commands.add_handler("app.refresh", HandlerTier.APPLICATION,
                         "my-app", None, refresh)
app.keymap.add_binding(KeyBinding(KeymapLayer.APPLICATION,
                                  make_chord("R", ("ctrl",)),
                                  command="app.refresh",
                                  provenance="my-app"))
```

Conflicts inside one layer and scope are reported as structured
`keymap conflict` diagnostics (AVUI-CMD-004), never silently dropped.

## What to read next

- [cli.md](cli.md) — the complete command surface
- [concepts.md](concepts.md) — the object model behind these mechanics
- [agent-harness.md](agent-harness.md) — the approval overlay's
  chord behavior in practice
