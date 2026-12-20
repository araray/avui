"""Curated reference metadata for the AVUI generated reference documents.

This module is the single editing surface for the prose/annotation layer of the
generated references under ``docs/reference/``.  Factual tables (types,
defaults, limits, enums, catalogs) always come from the normative artifacts and
the installed ``avui`` package; the data here only annotates what those
machines cannot know: purpose, provenance citations, semantics summaries, and
declarative examples.  ``scripts/generate_reference_docs.py`` validates that
every curated map covers exactly the registered catalog (no extras, no gaps)
before rendering, so this file and the registries cannot drift silently.

Specification citations refer to the checked-in master set under
``docs/specs/``.
"""

from __future__ import annotations

from typing import Any

# ---------------------------------------------------------------------------
# Declarative configuration sections (avui.app/v1) — spec file 07 §8.2.1
# ---------------------------------------------------------------------------

SECTION_ORDER = (
    "schema",
    "application",
    "imports",
    "settings",
    "providers",
    "models",
    "transforms",
    "bindings",
    "commands",
    "keymaps",
    "themes",
    "views",
    "persistence",
    "plugins",
    "control",
)

SECTION_INFO: dict[str, dict[str, str]] = {
    "schema": {
        "summary": "Document discriminator; always the literal `avui.app/v1`.",
        "provenance": "AVUI-CFG-003; [file 07, §8.1]",
    },
    "application": {
        "summary": "Application identity and the declared capability profile.",
        "provenance": "AVUI-CFG-024; [file 07, §8.2.1, §8.4]",
    },
    "imports": {
        "summary": "Composition units merged before validation.",
        "provenance": "AVUI-CFG-009; [file 07, §8.3.1]",
    },
    "settings": {
        "summary": "Runtime settings: frame budget, interrupt chord, approvals, colors, lint.",
        "provenance": "AVUI-CFG-024; [file 07, §8.2.1]; approvals per [file 09]",
    },
    "providers": {
        "summary": (
            "Data source declarations keyed by instance name. Declaring a "
            "command/command-stream provider makes the document an executable "
            "artifact regardless of trust profile."
        ),
        "provenance": "AVUI-CFG-001; [file 06, §7.1–7.3]; [file 07, §8.2.1]",
        "posture": (
            "executable-artifact: documents declaring `command`/`command-stream` "
            "providers (or `shell: true`) are classified, reported, and handled as "
            "executable content; `shell: true` additionally warns at startup and is "
            "rejected for non-owner-writable documents or under `--no-shell` "
            "(AVUI-CFG-001/002)."
        ),
    },
    "models": {
        "summary": "Typed application-side state: scalar, object, keyed-list, selection, tree, table, validation, stream.",
        "provenance": "[file 06, §7.6.1]; [file 07, §8.2.1]",
    },
    "transforms": {
        "summary": "Named value-transform expressions in the restricted grammar (no eval).",
        "provenance": "AVUI-DAT-029; [file 06, §7.6.3]",
    },
    "bindings": {
        "summary": "Typed edges delivering provider/model values into models and widget properties.",
        "provenance": "AVUI-DAT-026…034; [file 06, §7.6.2]",
    },
    "commands": {
        "summary": "Declarative command declarations referencing registered semantic commands.",
        "provenance": "[file 07, §8.2.1]; command system owned by [file 04, §5.6.7]",
        "posture": (
            "Declarative commands reference registered names only; a serialized "
            "callable is a schema error (AVUI-WID-014/AVUI-CFG-005). Agent exposure "
            "is explicit: `local` (default, not agent-invocable), `safe`, or "
            "`provider`."
        ),
    },
    "keymaps": {
        "summary": "Chord → command bindings resolved through the layered keymap precedence.",
        "provenance": "AVUI-CMD-004; [file 04, §5.6.6, §5.6.8]; [file 16, Table 17.15]",
    },
    "themes": {
        "summary": "Theme selection: named registered theme, path, inline styles/tokens, version.",
        "provenance": "[file 04, §5.5]; [file 07, §8.2.1]",
    },
    "views": {
        "summary": "Presentation trees of widget nodes with per-view focus targets.",
        "provenance": "[file 07, §8.2.1]; widget catalog owned by [file 05]",
    },
    "persistence": {
        "summary": "Opt-in persisted fields with sensitivity classification, snapshot path, bounds.",
        "provenance": "AVUI-SER-001…005; [file 13, §14.1.1]; [file 07, §8.2.1]",
        "posture": (
            "Fields spelled `<stable-id>.<field-key>` are captured into the legacy "
            "`avui.widgets/v1` snapshot section; `sensitivity: secret` values never "
            "reach the serializer."
        ),
    },
    "plugins": {
        "summary": "Plugin discovery entries: name, version, path, capabilities.",
        "provenance": "AVUI-PLG-001…003; [file 13, §14.3]; [file 07, §8.3.3]",
        "posture": (
            "Plugin loading requires the `plugins.load` capability allowlist/grant; "
            "plugin paths must not be world-writable ([file 14])."
        ),
    },
    "control": {
        "summary": "MCP/AHP control-plane enablement (disabled by default).",
        "provenance": "AVUI-CLI-013; [file 07, §8.6.3]; [file 10, §11.1]",
        "posture": (
            "`enabled: true` is a validation error under profiles without a control "
            "plane (`embedded-minimal`, `restricted`) and under inspect-only or "
            "restricted trust stances; enabling an adapter never grants authority "
            "beyond the listed capabilities."
        ),
    },
}

# Defaults that live in the runtime rather than the published schema, keyed by
# dotted path relative to a declaration (implementation truth; spec Table 7.9).
KEY_DEFAULTS: dict[str, str] = {
    "providers.*.mode": "read, tail, pull, or push (per provider type)",
    "providers.*.interval_from": "`completion`",
    "providers.*.initial_delay": "0",
    "providers.*.run_on_start": "`true`",
    "providers.*.timeout": "30 s",
    "providers.*.jitter": "0.1 (±10 %)",
    "providers.*.retry.max": "3",
    "providers.*.retry.backoff": "`exponential`",
    "providers.*.retry.base": "1.0 s",
    "providers.*.retry.cap": "30 s",
    "providers.*.stale_after": "none (never auto-stales; lint AVL-PROVIDER-NO-STALE-POLICY)",
    "providers.*.overlap": "`skip`",
    "providers.*.max_parallel": "2 (declaration required for `parallel`)",
    "providers.*.coalesce": "`latest-value` (scalars) / `append-concat` (record batches)",
    "providers.*.merge": "`replace` (`append` for tailing/streaming sources)",
    "providers.*.buffer.capacity": "10000 records",
    "providers.*.buffer.eviction": "`drop-oldest`",
    "providers.*.max_output": "8388608 bytes (8 MiB)",
    "providers.*.stderr": "`capture`",
    "providers.*.ok_exit_codes": "[0]",
    "providers.*.kill_grace_ms": "2000 ms",
    "providers.*.encoding": "`utf-8`",
    "providers.*.errors": "`replace`",
    "providers.*.interval": "required for polling providers",
    "models.*.buffer.capacity": "10000 records",
    "models.*.buffer.eviction": "`drop-oldest`",
    "bindings.*.update.mode": "`latest-value`",
    "bindings.*.queue.depth": "64",
    "bindings.*.queue.overflow": "`coalesce-latest`",
    "bindings.*.on_null": "`skip`",
    "bindings.*.on_error": "`keep-last-good`",
    "bindings.*.direction": "`one-way`",
    "persistence.max_size_bytes": "16777216 (16 MiB)",
    "persistence.write_interval": "5.0 s",
    "persistence.multi_instance": "`disable`",
}

KEY_NOTES: dict[str, str] = {
    "application.id": "reverse-DNS style, at least two dot-separated labels",
    "application.profile": "selects the widget/provider/capability allowlist matrix",
    "settings.target_fps": "frames per second bound shared with the backend",
    "settings.approvals.remembered_ttl_ms": "remembered-grant TTL (default 24 h)",
    "settings.approvals.timeouts": "per-request-class timeout rules; `on_timeout: allow` requires a trusted stance",
    "settings.colors": "color tier override; `auto` probes the terminal",
    "settings.unknown_keys": "`error` (default posture) or `warn`",
    "providers.*.argv": "preferred execution form; no shell intermediary",
    "providers.*.cmd": "tokenized with POSIX shell lexical rules, executed without a shell; pipes/redirections are validation errors",
    "providers.*.shell": "`true` marks the document executable and warns at startup",
    "providers.*.env": "merged over the inherited environment; `env_clear: true` starts empty",
    "providers.*.sandbox_hook": "integration point only; not a security boundary (AVUI-DAT-020)",
    "providers.*.steps": "test-provider script steps driven by the virtual clock",
    "providers.*.sources": "`provider:` references combined under `sync` policy",
    "providers.*.parser.kind": "selects the parser; per-kind options and behavior: see the [parser matrix](data-reference.md#parser-matrix)",
    "models.*.host": "`provider:` reference feeding the model directly",
    "models.*.value_type": "declared scalar type for validation",
    "bindings.*.source": "`provider:` or `model:` reference",
    "bindings.*.target": "`model:` or `widget:` reference",
    "bindings.*.transform": "registered transform names or named `transforms:` entries; ≤ 4096 entries",
    "bindings.*.stale_after": "binding-level freshness override (seconds)",
    "commands.*.agent": "explicit external-exposure declaration; default `local` (not agent-invocable)",
    "keymaps.*.when": "optional selector predicate narrowing the binding scope",
    "views.*.focus": "widget id receiving initial focus",
    "persistence.fields.*.sensitivity": "`public` / `internal` / `sensitive` / `secret`",
    "control.mcp.transport": "`stdio` (local) or `streamable-http` (network listener; never default)",
    "control.ahp.transport": "`ipc`, `message-port`, or `websocket`",
}

INTERPOLATION_ROWS: tuple[tuple[str, str, str], ...] = (
    ("`${env:NAME}`", "process environment variable", "value copied at resolution time; missing name is an unresolved-reference diagnostic"),
    ("`${file:path}`", "file read", "path is config-relative; bounded by the source limits"),
    ("`${arg:key}`", "CLI `--set key=value` value", "missing argument without default is a validation error"),
    ("`${cfg:/json/pointer}`", "elsewhere in the same document", "cycles are rejected; provenance follows the pointer"),
    ("`${secret:provider/path}`", "secret provider reference", "resolved late by the runtime; never inlined, logged, or snapshotted (AVUI-DAT-040)"),
)

# ---------------------------------------------------------------------------
# Widgets — spec file 05 (Table 6.2 catalog matrix + widget-spec sections),
# agent widgets per spec file 09, containers per file 04 Table 5.6.
# ---------------------------------------------------------------------------

WIDGET_INFO: dict[str, dict[str, Any]] = {
    "agent-approval": {
        "purpose": "Keyboard-complete consent overlay for capability-gated actions.",
        "family": "agent (agent-repl profile)",
        "release": "staged-1.0",
        "dimensions": "approval overlay state (`REQUESTED`/`PRESENTED`/`DECIDED`/`TIMED_OUT`/`WITHDRAWN`)",
        "data_widget": False,
        "events": "`approval.requested`, `approval.presented`, `approval.decided`, `approval.timed_out`, `approval.withdrawn`",
        "commands": "`approval.allow`, `approval.deny`, `approval.cycle_scope`, `approval.toggle_details`, `task.approval.open`",
        "style_role": "`dialog` (approval variant)",
        "persistence": "remembered grants only, under trust stances that permit them",
        "accessibility": "`dialog` role; redacted argument display with explicit reveal; `Esc` denies, never allows",
        "failure": "timeout default is deny unless a trusted profile configures otherwise; withdrawn requests restore focus with no grant",
        "owner": "[file 09, §10.3.1]",
        "example": "- type: agent-approval\n  id: consent\n",
    },
    "agent-composer": {
        "purpose": "Multi-line prompt composer with history, undo, completion, and external editor.",
        "family": "agent (agent-repl profile)",
        "release": "staged-1.0",
        "dimensions": "`EDITING`",
        "data_widget": False,
        "events": "`text.changed`, `text.submitted`",
        "commands": "`composer.submit`, `composer.cancel`, `composer.undo`, `composer.redo`, `composer.history.next`, `composer.history.previous`, `composer.complete`, `composer.completion.apply`, `composer.template.expand`, `composer.external_editor`",
        "style_role": "`textbox` (composer)",
        "persistence": "`composer.history` ring (default 500, secret-pattern filtered); `composer.draft` opt-in",
        "accessibility": "`textbox` role; paste never auto-submits",
        "failure": "oversized paste rejected and counted (default 256 KiB bound), never silently clipped; control characters other than newline/tab stripped",
        "owner": "[file 09, §10.2.2]",
        "example": "- type: agent-composer\n  id: prompt\n  history_capacity: 500\n  persist_history: true\n",
    },
    "agent-transcript": {
        "purpose": "Streaming session transcript over a bounded stream model.",
        "family": "agent (agent-repl profile)",
        "release": "staged-1.0",
        "dimensions": "`FOLLOWING`",
        "data_widget": True,
        "events": "`view.follow_paused`, `view.follow_resumed`",
        "commands": "`transcript.block.toggle`, `transcript.timestamps.toggle`, `view.scroll_*`, `view.search*`, `view.follow_toggle`, `text.copy`",
        "style_role": "`log` (transcript)",
        "persistence": "`transcript.meta` persisted; `transcript.content` opt-in (off by default, sensitive)",
        "accessibility": "`log` role; block roles and status markers exposed",
        "failure": "chunk bursts coalesce at lane 2 (≤ one repaint per frame interval); OSC always stripped",
        "owner": "[file 09, §10.2.1]",
        "example": "- type: agent-transcript\n  id: session-log\n  follow: true\n  timestamp_mode: relative\n",
    },
    "agent-diff-view": {
        "purpose": "Side-by-side or inline review surface for change sets with hunk navigation.",
        "family": "agent (agent-repl profile)",
        "release": "staged-1.0",
        "dimensions": "review mode",
        "data_widget": True,
        "events": "—",
        "commands": "`diff.hunk.next`, `diff.hunk.previous`, `diff.mode.toggle`, `diff.apply`, `diff.reject`, `diff.scroll.line`, `diff.scroll.page`",
        "style_role": "`diff` (`ins`/`del` sub-targets)",
        "persistence": "none by default",
        "accessibility": "region with per-hunk `additions`/`deletions` counts as text",
        "failure": "oversized diffs truncate per-hunk with a marker; review state survives resize",
        "owner": "[file 09, §10.3.3]",
        "example": "- type: agent-diff-view\n  id: patch\n  mode: side-by-side\n",
    },
    "agent-graph": {
        "purpose": "Task/agent dependency tree built on `tree-view` mechanics.",
        "family": "agent (agent-repl profile)",
        "release": "staged-1.0",
        "dimensions": "`CURSOR`, `SELECTED`, `EXPANDED`",
        "data_widget": True,
        "events": "`tree.node_expanded`, `tree.node_collapsed`, `tree.selection_changed`",
        "commands": "`task.cursor_*`, `task.branch.toggle`, `task.cancel`, `task.retry`, `task.detail.open`, `task.detail.close`, `task.log.open`, `task.selection.toggle`, `task.selection.clear`, `task.approval.open`",
        "style_role": "`tree` (graph node states)",
        "persistence": "none by default",
        "accessibility": "`tree` role with node state (`pending`/`running`/`waiting-approval`/`succeeded`/`failed`/`cancelled`) exposed",
        "failure": "`waiting-approval` nodes expose a chord raising the approval overlay directly",
        "owner": "[file 09, §10.3.4]",
        "example": "- type: agent-graph\n  id: tasks\n",
    },
    "agent-tool-inspector": {
        "purpose": "Tool-call table/tree with redacted arguments, status, and bounded previews.",
        "family": "agent (agent-repl profile)",
        "release": "staged-1.0",
        "dimensions": "`CURSOR`, `SELECTED`",
        "data_widget": True,
        "events": "—",
        "commands": "`tool.cursor.up`, `tool.cursor.down`, `tool.detail.toggle`, `tool.cancel`, `tool.retry`",
        "style_role": "`table` (inspector)",
        "persistence": "none by default",
        "accessibility": "`table`/`tree` role; redacted fields marked, not blank",
        "failure": "provider lifecycle maps onto row status `running`/`succeeded`/`failed`/`cancelled`; retry re-enters the approval path",
        "owner": "[file 09, §10.3.2]",
        "example": "- type: agent-tool-inspector\n  id: tools\n",
    },
    "button": {
        "purpose": "Invokes a semantic command or registered action.",
        "family": "baseline",
        "release": "core-1.0",
        "dimensions": "`PRESSED`, `BUSY`",
        "data_widget": False,
        "events": "`widget.activated` on successful dispatch",
        "commands": "the bound command plus `widget.activate`",
        "style_role": "`button` (sub-targets `label`, `mnemonic`; variants `default`/`primary`/`danger`)",
        "persistence": "none",
        "accessibility": "`button` role; name from `text` with mnemonic stripped; enabled state exposed",
        "failure": "handler runs off the render path; `BUSY` + disabled while an async command runs; `confirm` routes through a modal first",
        "owner": "[file 05, §6.2.2]",
        "example": "- type: button\n  id: refresh\n  text: \"&Refresh\"\n  command: command:refresh-now\n  variant: primary\n",
    },
    "canvas": {
        "purpose": "Bounded drawing surface for registered custom renderers.",
        "family": "custom",
        "release": "staged-1.0",
        "dimensions": "declared per custom type",
        "data_widget": "per declaration",
        "events": "declared per type, normalized through the §6.1 contract",
        "commands": "declared per type",
        "style_role": "declared by the custom type",
        "persistence": "declared fields under the type's state version (ADR-0004 chain)",
        "accessibility": "declared role and value exposure",
        "failure": "paint exceptions contained at the nearest error boundary; direct backend access disqualifies backend-neutral conformance",
        "owner": "[file 05, §6.3.1, §6.5]",
        "example": "- type: canvas\n  id: spark\n  renderer: sparkline\n  series: [0, 1, 2, 3, 4, 5, 6, 7, 6, 4, 2, 3, 6, 4, 1]\n",
    },
    "checkbox": {
        "purpose": "Boolean form control.",
        "family": "form",
        "release": "staged-1.0",
        "dimensions": "`CHECKED`",
        "data_widget": False,
        "events": "`form.value_changed`",
        "commands": "`form.toggle`",
        "style_role": "`checkbox` (sub-targets `box`, `indicator`, `label`)",
        "persistence": "checked state when declared",
        "accessibility": "`checkbox` role with checked state and label; indicator is a glyph difference, never color alone",
        "failure": "command dispatch failure leaves the prior checked state and surfaces the diagnostic",
        "owner": "[file 05, §6.3.1]",
        "example": "- type: checkbox\n  id: verbose\n  label: Verbose output\n  command: command:toggle-verbose\n",
    },
    "command-palette": {
        "purpose": "Overlay for searching commands, providers, and widgets by tag/ID/name.",
        "family": "selection",
        "release": "staged-1.0",
        "dimensions": "`CURSOR`, `OPEN`",
        "data_widget": False,
        "events": "`palette.invoked`",
        "commands": "`palette.open` plus the invoked command",
        "style_role": "`dialog` (sub-targets `item`, `match`)",
        "persistence": "none by default (recent actions are a session field owned by [file 09])",
        "accessibility": "popup semantics with the triggering widget as invoker",
        "failure": "commands bound to disabled entries render unavailable with the enablement reason, without executing",
        "owner": "[file 05, §6.3.1]; full palette surface [file 09, §10.5.3]",
        "example": "- type: command-palette\n  id: palette\n  items: model:demo.items\n  filter: \"\"\n",
    },
    "dialog": {
        "purpose": "Modal or modeless overlay with title, body, and ordered actions.",
        "family": "selection",
        "release": "staged-1.0",
        "dimensions": "`OPEN`",
        "data_widget": False,
        "events": "`dialog.opened`, `dialog.closed` (chosen action role)",
        "commands": "`dialog.accept`, `dialog.cancel`, `dialog.dismiss`",
        "style_role": "`dialog` (sub-targets `title`, `body`, `action-row`)",
        "persistence": "none by default; geometry recomputed on every open",
        "accessibility": "`dialog` role with title as name; modal semantics mark the rest of the tree inert",
        "failure": "resize re-centers and re-clamps; body scrolls under constrained size; focus restore falls back through scope history",
        "owner": "[file 05, §6.3.2]",
        "example": (
            "- type: dialog\n"
            "  id: confirm-quit\n"
            "  title: Quit?\n"
            "  body: Unsaved panels will close.\n"
            "  actions:\n"
            "    - {label: Cancel, command: \"\", role: cancel}\n"
            "    - {label: Quit, command: command:app.quit, role: default, variant: danger}\n"
        ),
    },
    "dock": {
        "purpose": "Edge-anchored container reserving top/bottom/left/right bands with a fill region.",
        "family": "container",
        "release": "core-1.0",
        "dimensions": "none",
        "data_widget": False,
        "events": "none beyond lifecycle",
        "commands": "none specific",
        "style_role": "`dock`",
        "persistence": "none by default",
        "accessibility": "presentation container",
        "failure": "zero-size bands collapse; insufficient space shrinks the fill region last",
        "owner": "[file 04, Table 5.6]; common contract [file 05, §6.1.1]",
        "example": (
            "- type: dock\n  id: chrome\n  edges: [top, fill, bottom]\n"
            '  extents: ["cells(1)", fill, "cells(1)"]\n  children:\n'
            "    - {type: label, id: title, text: Header}\n"
            "    - {type: label, id: middle, text: Workspace}\n"
            "    - {type: label, id: end, text: Footer}\n"
        ),
    },
    "flex": {
        "purpose": "One-dimensional container distributing space by grow/shrink weights.",
        "family": "container",
        "release": "core-1.0",
        "dimensions": "none",
        "data_widget": False,
        "events": "none beyond lifecycle",
        "commands": "none specific",
        "style_role": "`flex`",
        "persistence": "none by default",
        "accessibility": "presentation container",
        "failure": "integer distribution guarantees no lost cells; overflow shrinks per `shrink` weights down to minima",
        "owner": "[file 04, §5.4.3, Table 5.6]",
        "example": (
            "- type: flex\n"
            "  id: row\n"
            "  axis: horizontal\n"
            "  gap: 1\n"
            "  items:\n"
            "    - {grow: 1}\n"
            "    - {grow: 2}\n"
            "  children:\n"
            "    - type: label\n"
            "      id: left\n"
            "      text: One third\n"
            "    - type: label\n"
            "      id: right\n"
            "      text: Two thirds\n"
        ),
    },
    "frame": {
        "purpose": "Single-child container with optional title/footer chrome and padding.",
        "family": "container",
        "release": "core-1.0",
        "dimensions": "none",
        "data_widget": False,
        "events": "none beyond lifecycle",
        "commands": "none specific",
        "style_role": "`frame` (sub-targets `title`, `footer`)",
        "persistence": "none by default",
        "accessibility": "group with title as name when set",
        "failure": "zero content size hides the child without failing the frame",
        "owner": "[file 04, Table 5.6]",
        "example": "- type: frame\n  id: panel\n  title: Sensors\n  children:\n    - type: label\n      id: body\n      text: (empty)\n",
    },
    "grid": {
        "purpose": "Two-dimensional container with explicit tracks and cell placements.",
        "family": "container",
        "release": "core-1.0",
        "dimensions": "none",
        "data_widget": False,
        "events": "none beyond lifecycle",
        "commands": "none specific",
        "style_role": "`grid`",
        "persistence": "none by default",
        "accessibility": "presentation container",
        "failure": "integer track distribution; overlapping placements are a layout diagnostic",
        "owner": "[file 04, §5.4.3, Table 5.6]",
        "example": (
            "- type: grid\n"
            "  id: sheet\n"
            "  rows: [\"cells(3)\", \"cells(3)\"]\n"
            "  columns: [\"cells(20)\", \"fr(1)\"]\n"
            "  placements:\n"
            "    - {row: 0, column: 0}\n"
            "    - {row: 0, column: 1}\n"
            "    - {row: 1, column: 0, column_span: 2}\n"
            "  children:\n"
            "    - type: label\n"
            "      id: a\n"
            "      text: A\n"
            "    - type: label\n"
            "      id: b\n"
            "      text: B\n"
            "    - type: label\n"
            "      id: c\n"
            "      text: C\n"
        ),
    },
    "label": {
        "purpose": "Non-editable static or bound text.",
        "family": "baseline",
        "release": "core-1.0",
        "dimensions": "none",
        "data_widget": False,
        "events": "none beyond lifecycle",
        "commands": "`text.copy` when `selectable` is enabled",
        "style_role": "`label`",
        "persistence": "none by default",
        "accessibility": "`text` role; the full untruncated string is the accessible name even when ellipsized",
        "failure": "empty text paints background only; marquee pauses on inactive views and stops under reduced motion",
        "owner": "[file 05, §6.2.1]",
        "example": "- type: label\n  id: title\n  text: \"Storage explorer\"\n  align: center\n  max_length: 60\n",
    },
    "list-view": {
        "purpose": "Keyed sequence presentation over a keyed-list or table model.",
        "family": "baseline",
        "release": "core-1.0",
        "dimensions": "`CURSOR`, `SELECTED`",
        "data_widget": True,
        "events": "`list.selection_changed`, `list.item_activated`, `list.filter_changed`",
        "commands": "`list.cursor_next`, `list.cursor_prev`, `list.cursor_page`, `list.cursor_home`, `list.cursor_end`, `list.select_toggle`, `list.select_all`, `list.select_clear`, `list.filter`, `list.filter_clear`, `list.sort_cycle`, `model.export`",
        "style_role": "`listbox` (sub-targets `cursor`, `selected`, `match`, `count`)",
        "persistence": "selection keys and cursor key (stable keys, never indices)",
        "accessibility": "`listbox` role with `option` children; position-in-set and set-size from the logical model",
        "failure": "filtering produces an index vector without mutating the model; selection preserved by key across sort/filter/replace",
        "owner": "[file 05, §6.2.6]",
        "example": "- type: list-view\n  id: mounts\n  model: model:demo.items\n  row_key: label\n  selection: single\n  filter_mode: substring\n",
    },
    "markdown-view": {
        "purpose": "Bounded block-projected read-only markdown over `text-view`.",
        "family": "baseline",
        "release": "staged-1.0",
        "dimensions": "`FOLLOWING`",
        "data_widget": True,
        "events": "`markdown.link_activated`",
        "commands": "`markdown.goto_anchor`, `markdown.activate_link`",
        "style_role": "`markdown-view` (sub-targets per-kind `line-md-heading`…`line-md-unknown`, inline `span-md-bold`…`span-md-link`)",
        "persistence": "scroll anchor key, follow flag (inherited `text-view` behavior)",
        "accessibility": "`log` role per `text-view`; heading anchors exposed as text, links inert",
        "failure": "malformed or unterminated blocks render as `unknown` with a visible marker; renderer failures fall back and count instead of failing the frame",
        "owner": "[file 13, §13.3]",
        "example": "- type: markdown-view\n  id: answer\n  source: model:demo.stream\n  wrap: word\n  toc: true\n",
    },
    "menu": {
        "purpose": "Overlay menu over the keyed list model with separators and optional submenus.",
        "family": "selection",
        "release": "staged-1.0",
        "dimensions": "`CURSOR`, `OPEN`",
        "data_widget": False,
        "events": "`menu.invoked`",
        "commands": "`menu.invoke`, `overlay.dismiss`",
        "style_role": "`menu` (sub-targets `item`, `separator`, `disabled`, `match`)",
        "persistence": "none by default",
        "accessibility": "`menu` popup semantics; disabled items exposed with their reason",
        "failure": "items bound to disabled commands render unavailable with the enablement predicate evaluated without executing",
        "owner": "[file 05, §6.3.1]; submenus per AVUI-WID-036",
        "example": (
            "- type: menu\n"
            "  id: actions\n"
            "  # Seed the keyed list with label keys tools and divider before mount.\n"
            "  items: model:demo.items\n"
            "  separators: [divider]\n"
            "  submenus:\n"
            "    - parent: tools\n"
            "      items:\n"
            "        - {label: Quit, command: app.quit}\n"
        ),
    },
    "notification-center": {
        "purpose": "Bounded timed overlays for transient messages with severity styling.",
        "family": "status",
        "release": "staged-1.0",
        "dimensions": "severity value per notification",
        "data_widget": False,
        "events": "`notification.posted`, `notification.expired`, `notification.acknowledged`",
        "commands": "`notifications.dismiss`, `notifications.dismiss_all`, `notifications.open_history`",
        "style_role": "`notification` (sub-targets per severity; glyph + attribute, never color alone)",
        "persistence": "display policy (durations, muted severities) when declared",
        "accessibility": "`alert` role only when the posting code explicitly requests assertive delivery",
        "failure": "never steals focus or resizes the layout; overflow beyond `max_visible` counted and summarized as `+n more`",
        "owner": "[file 05, §6.3.3]",
        "example": "- type: notification-center\n  id: toasts\n  max_visible: 3\n  duration: 5\n  position: top-right\n",
    },
    "overlay": {
        "purpose": "Explicitly placed overlay layer over the base content.",
        "family": "container",
        "release": "core-1.0",
        "dimensions": "none",
        "data_widget": False,
        "events": "none beyond lifecycle",
        "commands": "`overlay.dismiss` per the declared dismiss policy",
        "style_role": "`overlay`",
        "persistence": "none by default",
        "accessibility": "presentation container; children participate normally",
        "failure": "placements clamp to the viewport; overlaps resolve by document order",
        "owner": "[file 04, §5.2.8, Table 5.6]",
        "example": "- type: overlay\n  id: badges\n  placements:\n    - {x: 0, y: 0, width: 20, height: 1}\n  children:\n    - type: label\n      id: badge\n      text: live\n",
    },
    "progress-bar": {
        "purpose": "Scalar progress presentation with clamping and indeterminate mode.",
        "family": "baseline",
        "release": "core-1.0",
        "dimensions": "`INDETERMINATE`",
        "data_widget": True,
        "events": "none beyond lifecycle",
        "commands": "none user-facing; value updates arrive through bindings",
        "style_role": "`progressbar` (sub-targets `fill`, `track`, `label`)",
        "persistence": "none",
        "accessibility": "`progressbar` role with formatted value text plus range; never bar length alone",
        "failure": "out-of-range values clamp (or error per `clamp_policy`); `min == max` renders empty with value text; indeterminate animation honors reduced motion",
        "owner": "[file 05, §6.2.5]",
        "example": "- type: progress-bar\n  id: cpu\n  model: model:demo.cpu\n  min: 0\n  max: 100\n  formatter: percent\n",
    },
    "radio-group": {
        "purpose": "Exclusive-choice control coordinated through a group-owned selection model.",
        "family": "form",
        "release": "staged-1.0",
        "dimensions": "`CHECKED`",
        "data_widget": False,
        "events": "`form.value_changed`",
        "commands": "`form.select_option`",
        "style_role": "`radio` (sub-targets `box`, `indicator`, `label`)",
        "persistence": "group value when declared",
        "accessibility": "`radio` roles with checked state; groups compose and nest without name collisions",
        "failure": "dispatch failure leaves the prior value and surfaces the command diagnostic",
        "owner": "[file 05, §6.3.1]",
        "example": (
            "- type: radio-group\n"
            "  id: window\n"
            "  options:\n"
            "    - {value: \"5m\", label: Five minutes}\n"
            "    - {value: \"1h\", label: One hour}\n"
            "  value: \"5m\"\n"
            "  command: command:set-window\n"
        ),
    },
    "scroll-view": {
        "purpose": "Scrolling viewport over a single child with axis control.",
        "family": "container",
        "release": "core-1.0",
        "dimensions": "scroll offsets",
        "data_widget": False,
        "events": "none beyond lifecycle",
        "commands": "`view.scroll_line`, `view.scroll_page`, `view.scroll_document`, `view.scroll_horizontal`, `view.scroll_to`",
        "style_role": "`scroll-view`",
        "persistence": "none by default",
        "accessibility": "scrollable region; keyboard scrolling complete without pointer",
        "failure": "offsets clamp to content bounds; too-small viewport degrades to a marker",
        "owner": "[file 04, Table 5.6]",
        "example": "- type: scroll-view\n  id: scroller\n  scroll_y: true\n  offset_y: 0\n  children:\n    - type: label\n      id: tall\n      text: long content\n",
    },
    "select": {
        "purpose": "Overlay choice surface with incremental narrowing over the keyed list model.",
        "family": "selection",
        "release": "staged-1.0",
        "dimensions": "`CURSOR`, `OPEN`",
        "data_widget": True,
        "events": "`select.chosen`",
        "commands": "`select.open`, `overlay.dismiss`",
        "style_role": "`combobox` (sub-targets `item`, `match`)",
        "persistence": "none by default",
        "accessibility": "`combobox` popup semantics with the triggering widget as invoker",
        "failure": "empty filter results render the empty presentation state",
        "owner": "[file 05, §6.3.1]",
        "example": "- type: select\n  id: mount-point\n  items: model:demo.items\n  placeholder: Choose a mount\n  filter: \"\"\n",
    },
    "split": {
        "purpose": "Two-or-more-pane container with proportional weights and minima.",
        "family": "container",
        "release": "core-1.0",
        "dimensions": "pane sizes",
        "data_widget": False,
        "events": "none beyond lifecycle",
        "commands": "none specific",
        "style_role": "`split`",
        "persistence": "none by default",
        "accessibility": "presentation container",
        "failure": "minima are honored before weights; overflow collapses the last pane first",
        "owner": "[file 04, Table 5.6]",
        "example": "- type: split\n  id: workspace\n  axis: horizontal\n  weights: [1, 2]\n  minima: [24, 48]\n  children:\n    - type: label\n      id: side\n      text: Side\n    - type: label\n      id: main\n      text: Main\n",
    },
    "stack": {
        "purpose": "Sequential container stacking children along an axis with optional tracks.",
        "family": "container",
        "release": "core-1.0",
        "dimensions": "none",
        "data_widget": False,
        "events": "none beyond lifecycle",
        "commands": "none specific",
        "style_role": "`stack`",
        "persistence": "none by default",
        "accessibility": "presentation container",
        "failure": "cross-fill and per-child tracks resolve with integer distribution; zero space collapses children in reverse document order",
        "owner": "[file 04, Table 5.6]",
        "example": "- type: stack\n  id: column\n  axis: vertical\n  gap: 0\n  children:\n    - type: label\n      id: first\n      text: First\n    - type: label\n      id: second\n      text: Second\n",
    },
    "status-bar": {
        "purpose": "Persistent contextual fields (mode, provider health, counts).",
        "family": "status",
        "release": "staged-1.0",
        "dimensions": "per-field presentation state",
        "data_widget": True,
        "events": "none beyond lifecycle (fields carry state individually)",
        "commands": "`status.refresh`",
        "style_role": "`status`",
        "persistence": "none by default",
        "accessibility": "`status` role; per-field state detail exposed",
        "failure": "fields participate in the seven presentation states individually; a failing field never blanks the bar",
        "owner": "[file 05, §6.3.3]",
        "example": (
            "- type: status-bar\n"
            "  id: status\n"
            "  fields:\n"
            "    - {id: mode, text: NORMAL, align: left, width: auto}\n"
            "    - {id: health, state: loading, align: right, width: flex, detail: connecting}\n"
        ),
    },
    "table": {
        "purpose": "High-density tabular presentation over a table model with column metadata.",
        "family": "baseline",
        "release": "core-1.0",
        "dimensions": "`CURSOR`, `SELECTED`, `SORTING`",
        "data_widget": True,
        "events": "`table.selection_changed`, `table.sort_changed`, `table.filter_changed`, `table.cell_activated`",
        "commands": "`table.cursor_move`, `table.cursor_page`, `table.cursor_edge`, `table.sort`, `table.filter`, `table.select_toggle`, `table.select_all`, `table.select_clear`, `table.resize_column`, `table.autowidth`, `model.export`",
        "style_role": "`table` (sub-targets `header`, `cursor-row`, `selected`, `zebra`, `sort-badge`, `cell-error`)",
        "persistence": "column widths and order, sort descriptors, selection keys",
        "accessibility": "`grid`/`table` role with row, column-header, and cell semantics; sort direction and filter counts as text",
        "failure": "auto widths sampled (default cap 1000 filtered rows), sorting off the render path, regex filters compile-guarded under a per-row budget, unformattable cells render a cell-error glyph without failing the row",
        "owner": "[file 05, §6.2.7]",
        "example": (
            "- type: table\n"
            "  id: filesystem-table\n"
            "  model: model:demo.table\n"
            "  row_key: mount\n"
            "  selection: row\n"
            "  pin_columns: 0\n"
            "  extra_cells: ignore\n"
        ),
    },
    "tabs": {
        "purpose": "One-visible-child container with an index selector.",
        "family": "container",
        "release": "core-1.0",
        "dimensions": "`active_index`",
        "data_widget": False,
        "events": "none beyond lifecycle",
        "commands": "`view.next`, `view.previous` move focus between panes; index changes through the bindable `active_index`",
        "style_role": "`tabs` (sub-targets `tab`, `active`)",
        "persistence": "active index when declared",
        "accessibility": "tab list semantics; inactive panes hidden from the semantic tree",
        "failure": "index clamps to the child range; too-small headers ellipsize per label rules",
        "owner": "[file 04, Table 5.6]",
        "example": "- type: tabs\n  id: panes\n  active_index: 0\n  children:\n    - type: label\n      id: first\n      text: First tab\n    - type: label\n      id: second\n      text: Second tab\n",
    },
    "text-area": {
        "purpose": "Multiline editable text.",
        "family": "baseline",
        "release": "core-1.0",
        "dimensions": "`EDITING`",
        "data_widget": False,
        "events": "`text.changed`",
        "commands": "`text.insert`, `text.delete`, `text.move_cursor`, `text.select`, `text.copy`, `text.cut`, `text.paste`, `view.toggle_wrap`",
        "style_role": "`text-view` (sub-targets `cursor`, `selection`, per-highlight-rule targets)",
        "persistence": "none by default",
        "accessibility": "`textbox` role",
        "failure": "wrap cached per `(line, content_width)`; lines over the configured maximum (default 64 KiB) hard-truncate with a marker; incremental UTF-8 decode never sprays replacement characters",
        "owner": "[file 05, §6.2.4]",
        "example": "- type: text-area\n  id: notes\n  wrap: word\n  selectable: true\n",
    },
    "text-input": {
        "purpose": "Single-line editable text with optional masking and validation.",
        "family": "baseline",
        "release": "core-1.0",
        "dimensions": "`EDITING`, `INVALID`",
        "data_widget": False,
        "events": "`text.changed`, `text.submitted`, `text.validation_failed`",
        "commands": "`text.insert`, `text.delete`, `text.move_cursor`, `text.select`, `text.copy`, `text.cut`, `text.paste`, `text.submit`",
        "style_role": "`text-input` (sub-targets `cursor`, `selection`, `placeholder`, `invalid`)",
        "persistence": "`value` only when declared and sensitivity-classified; password values never persisted, logged, or snapshotted",
        "accessibility": "`textbox` role; validation failure announced as description, not color alone",
        "failure": "paste bounded by bracketed-paste limits; validator exceptions caught and counted, surfacing as `INVALID` with a display-safe message",
        "owner": "[file 05, §6.2.3]",
        "example": "- type: text-input\n  id: query\n  placeholder: filter items\n  max_length: 120\n  mode: uncontrolled\n",
    },
    "text-view": {
        "purpose": "Read-only large-text/log presentation with follow mode.",
        "family": "baseline",
        "release": "core-1.0",
        "dimensions": "`FOLLOWING`",
        "data_widget": True,
        "events": "`view.searched`, `view.follow_paused`, `view.follow_resumed`",
        "commands": "`view.scroll_to`, `view.scroll_page`, `view.search`, `view.search_next`, `view.search_prev`, `view.toggle_wrap`, `view.follow_toggle`, `model.export`, `text.copy`",
        "style_role": "`text-view` (sub-targets `line-number`, `match`, `selection`)",
        "persistence": "scroll anchor key, follow flag",
        "accessibility": "`log` role; search match counts exposed as text",
        "failure": "stream input through an incremental UTF-8 decoder; `parse_ansi` is opt-in SGR-only for designated views, OSC always stripped",
        "owner": "[file 05, §6.2.4]",
        "example": "- type: text-view\n  id: log-view\n  model: model:demo.stream\n  wrap: none\n  follow: true\n",
    },
    "toggle": {
        "purpose": "Two-state switch control.",
        "family": "form",
        "release": "staged-1.0",
        "dimensions": "`CHECKED`",
        "data_widget": False,
        "events": "`form.value_changed`",
        "commands": "`form.toggle`",
        "style_role": "`switch` (sub-targets `box`, `indicator`, `label`)",
        "persistence": "checked state when declared",
        "accessibility": "`switch` role with checked state and label",
        "failure": "disabled and invalid render distinctly; dispatch failure keeps prior state",
        "owner": "[file 05, §6.3.1]",
        "example": "- type: toggle\n  id: follow\n  label: Follow output\n  checked: false\n",
    },
    "tree-view": {
        "purpose": "Hierarchical presentation over a tree model with lazy expansion.",
        "family": "baseline (staged set)",
        "release": "staged-1.0",
        "dimensions": "`CURSOR`, `SELECTED`, `EXPANDED`",
        "data_widget": True,
        "events": "`tree.node_expanded`, `tree.node_collapsed`, `tree.selection_changed`, `tree.branch_error`",
        "commands": "`tree.expand`, `tree.collapse`, `tree.toggle`, `tree.cursor_move`, `tree.cursor_page`, `tree.cursor_parent`, `tree.cursor_child`, `tree.cursor_edge`, `tree.select_toggle`, `tree.select_clear`",
        "style_role": "`tree` (sub-targets `connector`, `disclosure`, `cursor`, per-level indentation)",
        "persistence": "expanded-node keys and selection keys",
        "accessibility": "`tree` role with `treeitem` children; level, expanded state, position-in-set exposed",
        "failure": "lazy-load failure marks only the affected branch with the error treatment and offers retry; virtualization applies to the visible-node projection",
        "owner": "[file 05, §6.3.1]",
        "example": "- type: tree-view\n  id: repository-tree\n  nodes: model:demo.tree\n  node_key: id\n  lazy: false\n  connectors: auto\n",
    },
}

# ---------------------------------------------------------------------------
# Providers — spec file 06 Table 7.7 (type matrix)
# ---------------------------------------------------------------------------

PROVIDER_INFO: dict[str, dict[str, str]] = {
    "static": {
        "mode": "pull (once)",
        "acquisition": "fixed value or record list from configuration or code",
        "merge": "replace",
        "release": "core-1.0",
        "use": "menus, fixed headers, seeded forms",
    },
    "callable": {
        "mode": "pull",
        "acquisition": "registered trusted sync/async callable within the provider scope",
        "merge": "replace",
        "release": "core-1.0 (code-side; not declaratively constructible)",
        "use": "in-process metrics, computed values",
    },
    "timer": {
        "mode": "push",
        "acquisition": "scheduler ticks from the monotonic clock; virtual time in tests",
        "merge": "replace",
        "release": "core-1.0",
        "use": "clocks, periodic triggers, countdowns",
    },
    "file": {
        "mode": "pull (read) or push (tail)",
        "acquisition": "whole-file reads with size limits, or follow mode with rotation detection",
        "merge": "replace (read); append (tail)",
        "release": "core-1.0",
        "use": "logs, `/proc` files, drop folders",
    },
    "command": {
        "mode": "pull",
        "acquisition": "per-execution child process under the managed execution rules",
        "merge": "replace (snapshot)",
        "release": "core-1.0",
        "use": "`ps`, `df`, `kubectl get` snapshots",
    },
    "command-stream": {
        "mode": "push",
        "acquisition": "long-lived child process read incrementally",
        "merge": "append",
        "release": "core-1.0",
        "use": "`journalctl -f`, `tail -F` equivalents",
    },
    "system": {
        "mode": "pull",
        "acquisition": "platform APIs for CPU, memory, process, filesystem, network counters",
        "merge": "replace",
        "release": "core-1.0",
        "use": "system dashboards",
    },
    "channel": {
        "mode": "push",
        "acquisition": "typed pub/sub channel subscription normalized into envelopes",
        "merge": "append",
        "release": "core-1.0",
        "use": "in-process event/metric feeds, agent transcript plumbing",
    },
    "combined": {
        "mode": "pull or push",
        "acquisition": "derives from two or more providers under `sync` policy (`latest-all`, `latest-any`, `sequence-window`)",
        "merge": "declared per instance",
        "release": "core-1.0",
        "use": "status aggregation, computed panels",
    },
    "test": {
        "mode": "declared per script",
        "acquisition": "deterministic scripted values, latency, and faults against the virtual clock",
        "merge": "declared per script",
        "release": "core-1.0",
        "use": "golden tests, record/replay, soak harness",
    },
}

OPTIONAL_PROVIDER_INFO: dict[str, dict[str, str]] = {
    "http": {
        "mode": "pull",
        "acquisition": "controlled HTTP requests through the declared network stack",
        "merge": "replace",
        "release": "optional-capability (`network.http`)",
        "use": "JSON APIs",
    },
    "stream-socket": {
        "mode": "push",
        "acquisition": "UNIX/TCP socket or pipe line/event stream",
        "merge": "append",
        "release": "optional-capability (network/IPC grant)",
        "use": "local agents, telemetry feeds",
    },
}

PROVIDER_STATES: tuple[tuple[str, str, str], ...] = (
    ("`CREATED`", "configured and validated; no resources acquired", "empty/loading presentation"),
    ("`STARTING`", "acquiring resources (spawn, open, connect, timer)", "loading presentation"),
    ("`READY`", "operational within the freshness policy", "fresh (`good`)"),
    ("`STALE`", "last-good exists; no new good sample inside `stale_after`", "stale: last-good retained and marked"),
    ("`DEGRADED`", "recoverable errors or partial data; retry/backoff in progress", "degraded indicator; last-good distinguishable"),
    ("`FAILED`", "retry budget exhausted; slow probing continues (self-healing)", "error placeholder plus accessible diagnostic"),
    ("`STOPPING`", "stop or scope cancellation; releasing in-flight work", "data frozen until disposal"),
    ("`STOPPED`", "released and inactive; restart is explicit", "no data flow"),
)

PROVIDER_TRANSITIONS: tuple[tuple[str, str, str], ...] = (
    ("`CREATED → STARTING`", "start request (startup, view revival, refresh)", "capabilities granted per profile"),
    ("`STARTING → READY`", "resources acquired; scheduling/subscription active", "—"),
    ("`STARTING → FAILED`", "initialization error (spawn ENOENT, permission, refused)", "non-transient or retry budget exhausted"),
    ("`READY → STALE`", "monotonic clock passes last-good + `stale_after`", "a last-good value exists"),
    ("`STALE → READY`", "new good sample", "—"),
    ("`READY → DEGRADED`", "recoverable failure with last-good retained, or first retry", "error classified recoverable"),
    ("`STALE → DEGRADED`", "recoverable failure while already stale", "—"),
    ("`DEGRADED → READY`", "good sample after recovery", "retry/backoff state reset"),
    ("`DEGRADED → FAILED`", "consecutive failures reach `retry.max`", "—"),
    ("`FAILED → DEGRADED`", "slow-probe attempt entered", "provider not stopped"),
    ("`FAILED → READY`", "probe succeeds", "counters and backoff reset"),
    ("any non-terminal → `STOPPING`", "stop request, scope cancellation, teardown, shutdown", "—"),
    ("`STOPPING → STOPPED`", "scope teardown complete or grace expired", "final counters flushed"),
    ("`STOPPED → STARTING`", "explicit re-start (`status.refresh`, control plane)", "provider still registered"),
)

SAMPLE_ENVELOPE_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("`value`", "schema-typed payload", "scalar, mapping, or record batch; records carry buffer-monotonic identity"),
    ("`timestamp_ms`", "integer", "monotonic milliseconds at production; the only clock freshness uses"),
    ("`wall_timestamp_ms`", "integer, optional", "wall clock for display/logging only"),
    ("`sequence`", "integer", "strictly monotonic per provider instance; gap detection input"),
    ("`source_id`", "string", "the provider's `avui://` address; provenance survives fan-out"),
    ("`quality`", "enum", "`good` / `stale` / `degraded` / `error`"),
    ("`metadata`", "map", "run facts (exit code, duration, byte/record/malformed counts); secrets redacted before recording"),
)

PARSER_INFO: dict[str, dict[str, str]] = {
    "raw": {
        "options": "—",
        "output": "one record per line, single field `line`",
        "malformed": "never malformed after decoding; decode errors follow `errors` policy",
        "note": "`keep_raw` defaults true",
    },
    "lines": {
        "options": "`strip`, `skip_empty`, `skip_pattern`",
        "output": "as `raw`, with filtering",
        "malformed": "skipped lines counted separately from malformed",
        "note": "`skip_pattern` uses the bounded regex rule",
    },
    "columns": {
        "options": "`header`, `sep`, `maxsplit`, `skip_rows`, `names`",
        "output": "positional or named fields",
        "malformed": "short rows padded with nulls or skipped per `short_rows`; both counted",
        "note": "with `names`, `maxsplit` defaults to `len(names) − 1`",
    },
    "csv": {
        "options": "`delimiter`, `quotechar`, `header`, `dialect`",
        "output": "mapping records",
        "malformed": "unterminated quotes / column mismatches yield `_error` records, counted",
        "note": "RFC 4180 quoting; `keep_raw` defaults false",
    },
    "tsv": {
        "options": "as `csv` with tab delimiter",
        "output": "mapping records",
        "malformed": "as `csv`",
        "note": "—",
    },
    "json": {
        "options": "`path` (JSON Pointer or dotted), `array`",
        "output": "records extracted from one document",
        "malformed": "undecodable document is one run-level error (sample `quality: error`)",
        "note": "whole-document parser; input bounded by `max_output`",
    },
    "jsonl": {
        "options": "`strict`",
        "output": "one record per line",
        "malformed": "default: bad line → `_error` record, counted; `strict: true` → run-level error",
        "note": "the streaming workhorse for command output",
    },
    "regex": {
        "options": "`pattern` (named groups), `multiline`, `on_nomatch`",
        "output": "named-group mappings",
        "malformed": "`on_nomatch` selects counted skip, raw passthrough, or `_error` record",
        "note": "per-line execution budget; over-budget aborts with a `pattern too slow` run-level error",
    },
    "kv": {
        "options": "`sep` (default `=`), `pair_sep`, `unquote`",
        "output": "mapping records",
        "malformed": "pairs without `sep` skipped and counted",
        "note": "`key=value` streams, `/proc`-style files",
    },
    "proc": {
        "options": "`format` (`stat`, `meminfo`)",
        "output": "typed mappings per well-known format",
        "malformed": "format violations → `_error` records, counted",
        "note": "unsupported platform formats degrade or fail the provider per the lifecycle, with a diagnostic naming the format",
    },
    "passthrough": {
        "options": "—",
        "output": "records arrive already structured (callable/combined providers)",
        "malformed": "non-conforming structures → `_error` records, counted",
        "note": "schema-validated against the provider's declared record schema",
    },
}

MODEL_INFO: dict[str, dict[str, str]] = {
    "scalar": {
        "summary": "single typed value",
        "keys": "`value`, `value_type`, `validate` via bindings",
        "owner": "[file 06, §7.6.1]",
    },
    "object": {
        "summary": "fixed-shape mapping of named fields",
        "keys": "`values`",
        "owner": "[file 06, §7.6.1]",
    },
    "keyed-list": {
        "summary": "record sequence with stable per-record keys",
        "keys": "`key`",
        "owner": "[file 06, §7.6.1]",
    },
    "selection": {
        "summary": "shared selection set over another model's keys",
        "keys": "`host`, `keys`",
        "owner": "[file 06, §7.6.1]; [file 08]",
    },
    "tree": {
        "summary": "hierarchical nodes with parent links",
        "keys": "`node_key`, `parent_key`, `values`",
        "owner": "[file 06, §7.6.1]",
    },
    "table": {
        "summary": "records plus typed column metadata",
        "keys": "`key`, `columns` (`{key, name, type, width, sortable, filterable, hidden}`)",
        "owner": "[file 06, §7.6.1]",
    },
    "validation": {
        "summary": "validation state carrier for forms",
        "keys": "`values`",
        "owner": "[file 06, §7.6.1]",
    },
    "stream": {
        "summary": "append-only bounded record stream",
        "keys": "`key`, `buffer`",
        "owner": "[file 06, §7.6.1, §7.5]",
    },
}

TRANSFORM_INFO: dict[str, dict[str, str]] = {
    "to_number": {"summary": "coerce number/string/bool to a finite number", "args": "—"},
    "round": {"summary": "round away from zero", "args": "`digits` (default 0, clamped ±308)"},
    "scale": {"summary": "linear rescale", "args": "`factor` (default 1.0), `offset` (default 0.0)"},
    "clamp": {"summary": "clamp to bounds", "args": "`min`, `max` (optional numbers)"},
    "format_fixed": {"summary": "fixed-precision decimal text", "args": "`precision` (default 1)"},
    "percent": {"summary": "value/total as percentage text", "args": "`total` (default 100), `precision` (default 0)"},
    "format_bytes": {"summary": "human-readable byte size text", "args": "—"},
    "format_time": {"summary": "epoch seconds to clock text", "args": "`format` (default `%H:%M:%S`)"},
    "path": {"summary": "extract a sub-value by model path", "args": "`path` (dotted/pointer path)"},
    "coalesce": {"summary": "replace null with a fallback", "args": "`default`"},
    "map": {"summary": "apply a registered transform to each array element", "args": "`transform` (registered name)"},
    "filter": {"summary": "keep array elements accepted by a registered predicate", "args": "`predicate` (registered name)"},
    "project": {"summary": "select named fields from mappings/rows", "args": "`fields`"},
    "not": {"summary": "boolean negation", "args": "—"},
    "progress.count": {"summary": "progress record value/maximum count text; -- when indeterminate", "args": "—"},
    "progress.ratio": {"summary": "progress record as 0-1 ratio text; -- when indeterminate or empty range", "args": "—"},
    "progress.elapsed": {"summary": "progress record elapsed time as m:ss clock text; -- when indeterminate", "args": "—"},
    "progress.eta": {"summary": "progress record eta as m:ss clock text; -- when indeterminate or unknown", "args": "—"},
    "progress.speed": {"summary": "progress record speed as per-second text; -- when indeterminate or <= 0", "args": "—"},
    "progress.size": {"summary": "progress record as human-readable byte-size pair text; -- when indeterminate", "args": "—"},
}

COMMAND_INFO: dict[str, dict[str, str]] = {
    "app.diagnostics_dump": {"args": "`{ sink? }`", "enable": "always enabled; reserved emergency path", "binding": "`F12` (reserved), `Ctrl+\\` (rebindable)"},
    "app.force_quit_confirmation": {"args": "none", "enable": "second interrupt press inside the double-press window", "binding": "second interrupt press or `Ctrl+\\` in agent-repl"},
    "app.interrupt": {"args": "none", "enable": "turn or foreground command running", "binding": "`Ctrl+C` (agent profiles)"},
    "app.print_above": {"args": "`{ text }` (one line, ≤ 64 KiB)", "enable": "inside a managed `suspend_for`/`suspend_for_async` suspension only; elsewhere a structured `runtime.print_above.wrong_context` no-op with zero terminal writes", "binding": "none by default"},
    "app.quit": {"args": "none", "enable": "always enabled; reserved emergency path", "binding": "`F10` (reserved), `Ctrl+Q` (rebindable)"},
    "app.suspend": {"args": "none", "enable": "backend supports managed suspension", "binding": "none by default"},
    "approval.allow": {"args": "`{ scope?: once, session, scoped, or remembered }`", "enable": "approval overlay `PRESENTED`; `remembered` only where the stance permits", "binding": "overlay chords"},
    "approval.cycle_scope": {"args": "none", "enable": "overlay `PRESENTED`", "binding": "overlay chords"},
    "approval.deny": {"args": "none", "enable": "overlay `PRESENTED`", "binding": "`Esc` (never allows)"},
    "approval.toggle_details": {"args": "none", "enable": "overlay `PRESENTED`", "binding": "overlay chords"},
    "composer.cancel": {"args": "none", "enable": "composer has a pending submission or draft", "binding": "`Esc`"},
    "composer.complete": {"args": "none", "enable": "composer focused; completion adapter available", "binding": "`Tab`"},
    "composer.completion.apply": {"args": "none", "enable": "completion list open", "binding": "`Enter`/`Tab` in the completion list"},
    "composer.external_editor": {"args": "none", "enable": "configured editor available", "binding": "profile chord"},
    "composer.history.next": {"args": "none", "enable": "history navigation available", "binding": "`Down` in history"},
    "composer.history.previous": {"args": "none", "enable": "history navigation available", "binding": "`Up` in history"},
    "composer.redo": {"args": "none", "enable": "redo stack non-empty", "binding": "`Ctrl-Shift-Z`"},
    "composer.submit": {"args": "none", "enable": "draft non-empty", "binding": "`Enter`"},
    "composer.template.expand": {"args": "none", "enable": "draft contains a template trigger", "binding": "typing the trigger"},
    "composer.undo": {"args": "none", "enable": "undo stack non-empty", "binding": "`Ctrl-Z`"},
    "diff.apply": {"args": "none", "enable": "reviewable diff present with apply capability", "binding": "`a`"},
    "diff.hunk.next": {"args": "none", "enable": "diff view focused", "binding": "`n` / `Down`"},
    "diff.hunk.previous": {"args": "none", "enable": "diff view focused", "binding": "`p` / `Up`"},
    "diff.mode.toggle": {"args": "none", "enable": "diff view focused", "binding": "`m`"},
    "diff.reject": {"args": "none", "enable": "reviewable diff present", "binding": "`r`"},
    "diff.scroll.line": {"args": "`{ count?, direction? }`", "enable": "diff view focused", "binding": "cursor keys"},
    "diff.scroll.page": {"args": "`{ count?, direction? }`", "enable": "diff view focused", "binding": "`PageUp`/`PageDown`"},
    "dialog.accept": {"args": "none", "enable": "dialog open; valid form state where applicable", "binding": "`Enter`"},
    "dialog.cancel": {"args": "none", "enable": "dialog open", "binding": "`Esc`"},
    "dialog.dismiss": {"args": "none", "enable": "dialog open and dismissible per policy", "binding": "outside press per `dismiss_policy`"},
    "form.select_option": {"args": "`{ value }`", "enable": "radio group focused and option enabled", "binding": "arrow keys / click"},
    "form.toggle": {"args": "none", "enable": "checkbox/toggle enabled", "binding": "`Space`"},
    "list.cursor_end": {"args": "`{ count? }`", "enable": "list model non-empty", "binding": "`End`"},
    "list.cursor_edge": {"args": "`{ target }`", "enable": "list model non-empty", "binding": "`Home`/`End` variants"},
    "list.cursor_home": {"args": "`{ count? }`", "enable": "list model non-empty", "binding": "`Home`"},
    "list.cursor_move": {"args": "`{ count?, direction? }`", "enable": "list model non-empty", "binding": "`Up`/`Down`"},
    "list.cursor_next": {"args": "`{ count? }`", "enable": "list model non-empty", "binding": "`Down`"},
    "list.cursor_page": {"args": "`{ count?, direction? }`", "enable": "list model non-empty", "binding": "`PageUp`/`PageDown`"},
    "list.cursor_prev": {"args": "`{ count? }`", "enable": "list model non-empty", "binding": "`Up`"},
    "list.filter": {"args": "`{ pattern, mode? }`", "enable": "filterable list", "binding": "profile-defined"},
    "list.filter_clear": {"args": "none", "enable": "filter active", "binding": "`Esc` in filter"},
    "list.select_all": {"args": "none", "enable": "selection mode `multi`", "binding": "profile chord"},
    "list.select_clear": {"args": "none", "enable": "selection non-empty", "binding": "profile chord"},
    "list.select_toggle": {"args": "`{ key? }`", "enable": "selection mode `single`/`multi`", "binding": "`Space`"},
    "list.sort_cycle": {"args": "none", "enable": "sortable key declared", "binding": "profile-defined"},
    "markdown.activate_link": {"args": "`{ ordinal? }`", "enable": "markdown view focused with a live link near the viewport", "binding": "`Enter`"},
    "markdown.goto_anchor": {"args": "`{ slug }`", "enable": "markdown view with `anchors` enabled and the slug present", "binding": "host TOC surface"},
    "menu.invoke": {"args": "`{ item }`", "enable": "menu open; item enabled", "binding": "`Enter`; mnemonics"},
    "model.export": {"args": "`{ format, destination, scope, force? }`", "enable": "model exportable; `data.export` granted", "binding": "palette/command surface"},
    "notifications.dismiss": {"args": "`{ id? }`", "enable": "notification present", "binding": "profile-defined"},
    "notifications.dismiss_all": {"args": "none", "enable": "notifications visible", "binding": "profile chord"},
    "notifications.open_history": {"args": "none", "enable": "history non-empty", "binding": "profile chord"},
    "overlay.dismiss": {"args": "none", "enable": "topmost overlay dismissible per its policy", "binding": "`Esc`"},
    "palette.open": {"args": "`{ query? }`", "enable": "palette available in the active profile", "binding": "profile-defined"},
    "select.open": {"args": "none", "enable": "select focused and enabled", "binding": "`Enter`/`Down`"},
    "session.new": {"args": "none", "enable": "agent/REPL profile active", "binding": "profile-defined"},
    "status.refresh": {"args": "none", "enable": "owning provider restartable (`STOPPED → STARTING`)", "binding": "profile-defined"},
    "table.autowidth": {"args": "none", "enable": "table focused", "binding": "`=`"},
    "table.cursor_edge": {"args": "`{ target }`", "enable": "table model non-empty", "binding": "`Home`/`End` variants"},
    "table.cursor_move": {"args": "`{ count?, direction? }`", "enable": "table model non-empty", "binding": "cursor keys"},
    "table.cursor_page": {"args": "`{ count?, direction? }`", "enable": "table model non-empty", "binding": "`PageUp`/`PageDown`"},
    "table.filter": {"args": "`{ pattern, mode? }`", "enable": "filterable table", "binding": "profile-defined"},
    "table.resize_column": {"args": "`{ column, width }`", "enable": "column resizable", "binding": "separator drag"},
    "table.select_all": {"args": "none", "enable": "selection mode admits it", "binding": "profile chord"},
    "table.select_clear": {"args": "none", "enable": "selection non-empty", "binding": "profile chord"},
    "table.select_toggle": {"args": "`{ key? }`", "enable": "selection mode `row`/`multi_row`/`cell`", "binding": "`Space`"},
    "table.sort": {"args": "`{ widget, key, direction? }`", "enable": "sortable column set non-empty", "binding": "header click / document keymap"},
    "task.approval.open": {"args": "`{ node }`", "enable": "node `waiting-approval`", "binding": "node chord"},
    "task.branch.toggle": {"args": "`{ node }`", "enable": "node expandable", "binding": "`Left`/`Right`"},
    "task.cancel": {"args": "`{ node }`", "enable": "node `running`/`pending`", "binding": "profile chord"},
    "task.cursor.child": {"args": "none", "enable": "node expandable", "binding": "`Right`"},
    "task.cursor.move": {"args": "`{ count?, direction? }`", "enable": "graph focused", "binding": "`Up`/`Down`"},
    "task.cursor.page": {"args": "`{ count?, direction? }`", "enable": "graph focused", "binding": "`PageUp`/`PageDown`"},
    "task.cursor.parent": {"args": "none", "enable": "node has a parent", "binding": "`Left`"},
    "task.detail.close": {"args": "none", "enable": "detail pane open", "binding": "`Esc`"},
    "task.detail.open": {"args": "`{ node }`", "enable": "node selected", "binding": "`Enter`"},
    "task.log.open": {"args": "`{ node }`", "enable": "node has a log link", "binding": "`l`"},
    "task.retry": {"args": "`{ node }`", "enable": "node `failed`/`cancelled`", "binding": "profile chord"},
    "task.selection.clear": {"args": "none", "enable": "selection non-empty", "binding": "`Esc`"},
    "task.selection.toggle": {"args": "`{ node }`", "enable": "graph focused", "binding": "`Space`"},
    "text.copy": {"args": "none", "enable": "selection exists (or selectable label)", "binding": "`Ctrl+C` with selection (agent profiles); profile chords elsewhere"},
    "text.cut": {"args": "none", "enable": "selection exists and editable", "binding": "`Ctrl+X`"},
    "text.delete": {"args": "`{ count, unit }`", "enable": "editable text focused, not read-only", "binding": "`Backspace`/`Delete`"},
    "text.insert": {"args": "`{ text }`", "enable": "editable text focused, not read-only", "binding": "typing"},
    "text.move_boundary": {"args": "`{ target, domain }`", "enable": "editable text focused", "binding": "`Ctrl`+cursor (word boundaries)"},
    "text.move_cursor": {"args": "`{ target, domain }` (grapheme domain)", "enable": "editable text focused", "binding": "cursor keys"},
    "text.move_line": {"args": "`{ count }`", "enable": "multiline editor focused", "binding": "`Up`/`Down` in area"},
    "text.move_page": {"args": "`{ count }`", "enable": "multiline editor focused", "binding": "`PageUp`/`PageDown` in area"},
    "text.paste": {"args": "`{ payload? }`", "enable": "clipboard capability granted", "binding": "paste chord"},
    "text.select": {"args": "`{ range, domain }`", "enable": "editable/selectable text focused", "binding": "`Shift`+cursor; drag"},
    "text.submit": {"args": "none", "enable": "validator passes or absent", "binding": "`Enter` (single-line input)"},
    "tool.cancel": {"args": "`{ toolCallId }`", "enable": "inspector row `running`", "binding": "profile chord"},
    "tool.cursor.down": {"args": "none", "enable": "inspector focused", "binding": "`Down`"},
    "tool.cursor.up": {"args": "none", "enable": "inspector focused", "binding": "`Up`"},
    "tool.detail.toggle": {"args": "none", "enable": "inspector row selected", "binding": "`Enter`/`d`"},
    "tool.retry": {"args": "`{ toolCallId }`", "enable": "row terminal; capability grant path re-entered", "binding": "profile chord"},
    "transcript.block.toggle": {"args": "none", "enable": "transcript focused on a block", "binding": "`Tab`/`b`"},
    "transcript.timestamps.toggle": {"args": "none", "enable": "transcript focused", "binding": "`t`"},
    "tree.collapse": {"args": "`{ node }`", "enable": "node expanded", "binding": "`Left`"},
    "tree.cursor_child": {"args": "none", "enable": "node expandable", "binding": "`Right`"},
    "tree.cursor_edge": {"args": "`{ target }`", "enable": "tree non-empty", "binding": "`Home`/`End` variants"},
    "tree.cursor_move": {"args": "`{ count?, direction? }`", "enable": "tree non-empty", "binding": "`Up`/`Down`"},
    "tree.cursor_page": {"args": "`{ count?, direction? }`", "enable": "tree non-empty", "binding": "`PageUp`/`PageDown`"},
    "tree.cursor_parent": {"args": "none", "enable": "node has a parent", "binding": "`Left` at a leaf"},
    "tree.expand": {"args": "`{ node }`", "enable": "node collapsed (or lazy load)", "binding": "`Right`"},
    "tree.select_clear": {"args": "none", "enable": "selection non-empty", "binding": "`Esc`"},
    "tree.select_toggle": {"args": "`{ key? }`", "enable": "selection mode admits it", "binding": "`Space`"},
    "tree.toggle": {"args": "`{ node }`", "enable": "node expandable", "binding": "disclosure click"},
    "focus.next": {"args": "none", "enable": "another focusable widget in traversal order", "binding": "`Tab` (framework default; AVUI-FOC-003)"},
    "focus.previous": {"args": "none", "enable": "another focusable widget in traversal order", "binding": "`Shift-Tab` (framework default; AVUI-FOC-003)"},
    "view.follow_toggle": {"args": "none", "enable": "text view with `follow` support", "binding": "profile-defined"},
    "view.next": {"args": "none", "enable": "more than one view/pane in scope", "binding": "`Ctrl-Tab`"},
    "view.previous": {"args": "none", "enable": "more than one view/pane in scope", "binding": "`Ctrl-Shift-Tab`"},
    "view.scroll_document": {"args": "`{ direction }`", "enable": "scrollable content", "binding": "`Home`/`End`-family"},
    "view.scroll_horizontal": {"args": "`{ count, direction }`", "enable": "`wrap: none` content wider than viewport", "binding": "`Shift`+wheel / chords"},
    "view.scroll_line": {"args": "`{ count?, direction? }`", "enable": "scrollable content", "binding": "cursor keys / wheel"},
    "view.scroll_page": {"args": "`{ direction, count? }`", "enable": "scrollable content exceeds viewport", "binding": "`PageUp`/`PageDown`; wheel"},
    "view.scroll_to": {"args": "`{ offset }` or `{ anchor }`", "enable": "scrollable content", "binding": "anchor navigation"},
    "view.search": {"args": "`{ pattern }`", "enable": "searchable text view", "binding": "profile-defined"},
    "view.search_next": {"args": "none", "enable": "search active", "binding": "`n`"},
    "view.search_prev": {"args": "none", "enable": "search active", "binding": "`N`"},
    "view.toggle_wrap": {"args": "none", "enable": "text view with `wrap` support", "binding": "`w`"},
    "widget.activate": {"args": "none", "enable": "focused widget enabled, available, declares activation", "binding": "`Enter`, `Space`; pointer click (converged)"},
}

CONTROL_SIDE_EFFECTS: tuple[tuple[str, str], ...] = (
    ("S0", "read — no state change, safe to cache and retry"),
    ("S1", "ui-local — changes only operator-local presentation state (focus, scroll, selection)"),
    ("S2", "mutating — changes application-authoritative state; approval routing when marked sensitive"),
    ("S3", "critical — destructive, process-spawning, or data-egress effects; approval overlay unless a remembered grant applies"),
)

PRESENTATION_STATES: tuple[tuple[str, str, str, str], ...] = (
    ("Empty", "model present, zero records", "placeholder text — the configured `empty_text`, defaulting to `(empty)`", "cursor/selection cleared; focusable; refresh available"),
    ("Loading", "provider starting or first sample pending", "busy indicator plus optional skeleton rows; static `loading…` under reduced motion", "input accepted where safe; cancellation available for long loads"),
    ("Stale", "no good sample inside `stale_after`; last-good retained", "last-good dimmed or badged with a staleness glyph plus age text", "full interaction against last-good; explicit refresh"),
    ("Degraded", "provider `DEGRADED` or sample `quality: degraded`", "degraded glyph plus last-good/partial content, distinguishable from fresh and stale", "full interaction; diagnostic via inspector; explicit refresh"),
    ("Error", "provider failed or binding error; recoverable", "error placeholder with display-safe message and glyph; last-good may remain, distinguishable", "retry offered when retry-safe; never crashes the frame"),
    ("Unavailable", "required capability absent", "feature placeholder or degraded rendering plus unavailability glyph naming the capability", "affected commands report unavailability; rest of the widget functions"),
    ("Permission-denied", "trust/capability policy denies the source or action", "lock glyph with short explanation; no data rendered", "navigable, never traps focus; request-access where policy allows"),
)

WIDGET_LIFECYCLE: tuple[tuple[str, str, str], ...] = (
    ("`on_create`", "construction completes, before insertion", "no tree access; no painting; property initialization only"),
    ("`on_mount`", "entering `MOUNTED`", "runtime queue; scoped tasks/subscriptions owned by the widget scope"),
    ("`on_ready`", "first laid-out and painted frame", "at most once per mount; asynchronous; cancellable on unmount"),
    ("`on_show` / `on_hide`", "effective-visibility edges", "no layout mutation; invalidation requests only"),
    ("`on_suspend` / `on_resume`", "managed application suspension/resume", "asynchronous; cancellable; never blocks terminal restoration"),
    ("`on_unmount`", "entering `DISPOSING`", "cancels the widget scope; later queued hooks dropped and counted"),
    ("`on_dispose`", "entering `DISPOSED`", "synchronous and bounded; non-runtime resource release only"),
)

COMMON_WIDGET_PROPERTIES: tuple[tuple[str, str, str], ...] = (
    ("`type`", "const: the registered widget type name", "required"),
    ("`id`", "identifier, `^[A-Za-z][A-Za-z0-9._/-]{0,127}$`, unique per app", "required"),
    ("`tags` / `classes`", "non-unique grouping strings (unique within each list)", "optional"),
    ("`style`", "Concrete `fg`, `bg` and `attrs` patch, applied after theme rules and before state overlays.", "no"),
    ("`constraints`", "Intrinsic width and height bounds in cells. Use `width`, `height`, `min_width`, `min_height`, `max_width` and `max_height` with nonnegative integers or `cells(n)`.", "no"),
    ("`theme`", "Pin this subtree to an inline theme declared in the document, e.g. `theme:night`.", "no"),
    ("`children` / `slots`", "child tree / named slot map (container types only)", "per type"),
    ("`x-*`", "extension keys (`^x-[A-Za-z0-9][A-Za-z0-9._-]*$`) preserved for tooling", "optional"),
)

CONFIG_EXAMPLE = """\
```yaml
schema: avui.app/v1
application:
  name: Metrics
  id: com.example.metrics
  profile: dashboard

providers:
  clock:
    type: timer
    interval: 1
    stale_after: 3
  processes:
    type: command
    argv: [ps, -eo, "pid,comm,%cpu"]
    parser:
      kind: columns
      names: [pid, command, cpu]
      skip_rows: 1
    interval: 5
    timeout: 3
    stale_after: 15

models:
  now:
    type: scalar
    value_type: string
  process-rows:
    type: table
    key: pid
    columns:
      - {key: pid, name: PID, type: string, width: "cells(8)"}
      - {key: command, name: Command, type: string, width: "fr(1)"}
      - {key: cpu, name: CPU %, type: string, width: "cells(8)"}

bindings:
  - {id: clock-feed, source: "provider:clock", target: "model:now"}
  - {id: process-feed, source: "provider:processes", target: "model:process-rows"}

commands:
  quit: {command: command:app.quit}

keymaps:
  - {key: Ctrl+X, command: command:quit}

views:
  main:
    focus: process-table
    children:
      - type: dock
        id: chrome
        edges: [top, fill, bottom]
        extents: ["cells(1)", fill, "cells(1)"]
        children:
          - type: label
            id: clock-label
            text: ""
            align: center
          - type: table
            id: process-table
            model: model:process-rows
            row_key: pid
            selection: row
          - type: status-bar
            id: status
            fields:
              - {id: mode, text: NORMAL, align: left}
```
"""

PROVIDER_EXAMPLE = """\
```yaml
providers:
  processes:
    type: command
    argv: [ps, -eo, "pid,comm,%cpu"]
    parser:
      kind: columns
      names: [pid, command, cpu]
      skip_rows: 1
      short_rows: pad
    interval: 5
    interval_from: completion
    timeout: 3
    jitter: 0.05
    retry: {max: 3, backoff: exponential, base: 1, cap: 30}
    stale_after: 15
    overlap: skip
    max_output: 8388608
    stderr: capture
    ok_exit_codes: [0]
  journal:
    type: command-stream
    cmd: journalctl -f -n 0 -o json
    parser: {kind: jsonl}
    buffer: {capacity: 5000, eviction: drop-oldest}
```
"""

BINDING_EXAMPLE = """\
```yaml
transforms:
  cpu-fixed: "round(value, 1)"

bindings:
  - id: cpu-percent
    source: "provider:cpu-snapshot"
    target: "model:cpu"
    transform:
      - "value[0].cpu_pct"
      - "round(value, 1)"
    update: {mode: sample-every-N, n: 5}
    queue: {depth: 64, overflow: coalesce-latest}
    on_error: keep-last-good
    stale_after: 30
```
"""
