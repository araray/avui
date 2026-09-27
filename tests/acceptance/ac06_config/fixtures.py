"""Deterministic AC-06 fixture documents and corpus declarations.

Documents are module constants so every run of a scenario expands the exact
same bytes. The oversize and shell corpora intentionally reuse the committed
B06-S2 hostile fixtures under ``tests/security/fixtures`` rather than
duplicating them.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SECURITY_FIXTURES = REPO_ROOT / "tests" / "security" / "fixtures"
MIGRATION_FIXTURES = REPO_ROOT / "python" / "tests" / "fixtures" / "migration"

# A minimal valid, inert core document (no providers, no commands).
VALID_CORE = """\
schema: avui.app/v1
application:
  name: Demo
  id: com.example.demo
  profile: core
views:
  main:
    children:
      - type: label
        id: hello
        text: Hello acceptance
"""

# The same model expressed as JSON: model-identical, byte-different, and
# `config normalize` must reduce both to one canonical form.
VALID_CORE_JSON = """\
{
  "schema": "avui.app/v1",
  "application": {"name": "Demo", "id": "com.example.demo", "profile": "core"},
  "views": {"main": {"children": [
    {"type": "label", "id": "hello", "text": "Hello acceptance"}
  ]}}
}
"""

# A valid dashboard document with an argv (non-shell) command provider,
# includes, and interpolation: the AC-06 composition surface.
VALID_DASHBOARD_MAIN = """\
schema: avui.app/v1
application:
  name: Composed
  id: com.example.composed
  profile: core
imports:
  - {from: part.yaml, as: part}
providers:
  local:
    type: command
    argv: [/usr/bin/touch, "@MARKER@"]
    parser: {kind: lines}
    interval: 5
    stale_after: 20
models:
  rows:
    type: table
    key: line
    columns:
      - {key: line, name: Line, type: string, width: "cells(20)"}
bindings:
  - id: feed
    source: provider:local
    target: model:rows
    merge: replace
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - type: table
            id: t
            model: model:rows
          - {type: label, id: greet, text: "${env:AC06_GREETING}"}
"""

# A schema-valid view whose children list has more than one root. The two
# realizations currently disagree on `explain-layout` for it: the C++
# construction stage refuses a multi-root view ("a runnable view requires
# exactly one root") while the Python layout explainer accepts it. The
# divergence is pinned as today's observable, not silently normalized.
MULTI_ROOT_VIEW = """\
schema: avui.app/v1
application:
  name: MultiRoot
  id: com.example.multi-root
  profile: core
views:
  main:
    children:
      - {type: label, id: first, text: one}
      - {type: label, id: second, text: two}
"""

VALID_DASHBOARD_PART = """\
schema: avui.app/v1
application:
  name: Part
  id: com.example.part
  profile: core
providers:
  static-part:
    type: static
    value: 7
"""

INVALID_CORPUS: tuple[tuple[str, str], ...] = (
    (
        "unknown-schema",
        "schema: avui.other/v9\napplication: {name: X, id: com.example.x}\n",
    ),
    (
        "missing-application",
        "schema: avui.app/v1\n",
    ),
    (
        "wrong-type-application",
        (
            "schema: avui.app/v1\n"
            "application: [not, a, mapping]\n"
        ),
    ),
    (
        "unknown-widget",
        (
            "schema: avui.app/v1\n"
            "application: {name: X, id: com.example.x, profile: core}\n"
            "views:\n"
            "  main:\n"
            "    children:\n"
            "      - {type: nonexistence, id: w}\n"
        ),
    ),
    (
        "dangling-reference",
        (
            "schema: avui.app/v1\n"
            "application: {name: X, id: com.example.x, profile: core}\n"
            "views:\n"
            "  main:\n"
            "    children:\n"
            "      - {type: label, id: w, text: nope, theme: theme:absent}\n"
        ),
    ),
    (
        "duplicate-key",
        "schema: avui.app/v1\napplication: {name: X, id: com.example.x}\n"
        "a: 1\na: 2\n",
    ),
    (
        "non-finite-float",
        "schema: avui.app/v1\nsettings: {target_fps: .nan}\n",
    ),
    (
        "int-overflow",
        "schema: avui.app/v1\nsettings: {target_fps: 99999999999999999999}\n",
    ),
)

# The C++ yaml-cpp LoadAll hang and the Python empty-document AttributeError
# are documented pre-existing defects (B06-S2 corpus pins the Python one).
# The packs record their current observable behavior verbatim.
DEFECT_EMPTY_DOCUMENT = ""
DEFECT_LONE_COMMA = ","

# Control-plane enablement: valid under agent-repl + trusted stance, a
# validation error under the default inspect-only tooling stance.
CONTROL_ENABLEMENT = """\
schema: avui.app/v1
application: {name: CtrlDemo, id: com.example.ctrl, profile: agent-repl}
control:
  mcp:
    enabled: true
    transport: stdio
    capabilities: [control.mcp]
views:
  main:
    focus: input
    children:
      - {type: text-input, id: input}
"""

# Include/interpolation hostile corpus (each name maps to a document body;
# escape/absolute/network/cycle fixtures are expanded per name in scenarios).
INCLUDE_PARTNER_BASE = """\
schema: avui.app/v1
application: {name: Base, id: com.example.base, profile: core}
"""

INCLUDE_CORPUS: dict[str, str] = {
    "escape": (
        "schema: avui.app/v1\n"
        "application: {name: Esc, id: com.example.esc, profile: core}\n"
        "imports: [{from: ../../../../etc/passwd, as: sys}]\n"
    ),
    "absolute": (
        "schema: avui.app/v1\n"
        "application: {name: Abs, id: com.example.abs, profile: core}\n"
        "imports: [{from: /etc/passwd, as: sys}]\n"
    ),
    "network": (
        "schema: avui.app/v1\n"
        "application: {name: Net, id: com.example.net, profile: core}\n"
        "imports: [{from: https://evil.example/x.yaml, as: remote}]\n"
    ),
    "package": (
        "schema: avui.app/v1\n"
        "application: {name: Pkg, id: com.example.pkg, profile: core}\n"
        "imports: [{from: 'pkg:avui/widgets', as: pkg}]\n"
    ),
}

INTERPOLATION_UNRESOLVED = """\
schema: avui.app/v1
application: {name: Env, id: com.example.env, profile: core}
views:
  main:
    children:
      - {type: label, id: l, text: "${env:AC06_DEFINITELY_UNSET_VARIABLE}"}
"""

INTERPOLATION_RESOLVED = """\
schema: avui.app/v1
application: {name: Env, id: com.example.env, profile: core}
views:
  main:
    children:
      - {type: label, id: l, text: "${env:AC06_GREETING}"}
"""


def hostile_fixture(name: str) -> Path:
    """Return a committed B06-S2 hostile fixture by file name."""

    path = SECURITY_FIXTURES / name
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def legacy_fixture() -> Path:
    """Return the committed AVUI2 legacy migration fixture."""

    path = MIGRATION_FIXTURES / "avui2_system_monitor.yaml"
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


__all__ = [
    "CONTROL_ENABLEMENT",
    "DEFECT_EMPTY_DOCUMENT",
    "DEFECT_LONE_COMMA",
    "INCLUDE_CORPUS",
    "INCLUDE_PARTNER_BASE",
    "INVALID_CORPUS",
    "INTERPOLATION_RESOLVED",
    "INTERPOLATION_UNRESOLVED",
    "MULTI_ROOT_VIEW",
    "SECURITY_FIXTURES",
    "VALID_CORE",
    "VALID_CORE_JSON",
    "VALID_DASHBOARD_MAIN",
    "VALID_DASHBOARD_PART",
    "hostile_fixture",
    "legacy_fixture",
]
