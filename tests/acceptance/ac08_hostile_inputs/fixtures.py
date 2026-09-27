"""Deterministic AC-08 fixture documents and corpus references.

The shell/inline-secret, alias-bomb, and deep-nesting fixtures are the
committed B06-S2 hostile corpus artifacts (``tests/security/``); this pack
references them in place instead of duplicating them.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SECURITY_ROOT = REPO_ROOT / "tests" / "security"
CORPUS_PATH = SECURITY_ROOT / "hostile_corpus.json"

# A core-profile command provider that escapes through the shell. Under the
# default inspect-only tooling stance this must be rejected (AVC-SECURITY-
# SHELL per AVUI-CFG-002 for the trusted-profile corpus fixture) or denied by
# the profile capability gate, and it must never execute.
SHELL_MANIFEST = """\
schema: avui.app/v1
application:
  name: ShellDemo
  id: com.example.shell-demo
  profile: core
providers:
  p:
    type: command
    shell: true
    command: "/usr/bin/touch @MARKER@"
    parser: {kind: lines}
    interval: 5
    stale_after: 20
views:
  main:
    children:
      - {type: label, id: l, text: hi}
"""

# A command provider without shell: legal at validation, classified as an
# executable artifact, and the marker proves whether any path executed it.
EXEC_MANIFEST = """\
schema: avui.app/v1
application:
  name: ExecDemo
  id: com.example.exec-demo
  profile: core
providers:
  p:
    type: command
    argv: [/usr/bin/touch, @MARKER@]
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
    source: provider:p
    target: model:rows
    merge: replace
views:
  main:
    children:
      - type: table
        id: t
        model: model:rows
"""

# Document text carrying CSI, OSC title, OSC hyperlink, and DCS payloads.
# AVUI-TXT-006 requires OSC sequences to always be stripped; the render-once
# plain-text path currently emits them verbatim in BOTH realizations (pinned
# defect recorded by the pack and routed to the render owners).
HOSTILE_TEXT_LABEL = """\
schema: avui.app/v1
application:
  name: HostileText
  id: com.example.hostile-text
  profile: core
views:
  main:
    children:
      - type: label
        id: l
        text: "a\\x1b]0;pwned-title\\x07b\\x1b[31mRED\\x1b[0mc\\x1b]8;;http://evil.example/x\\x07link\\x1b]8;;\\x07d\\x1bPq#0;2;0;0;0\\x1b\\\\e"
"""

# The committed B06-S2 fixture names this pack drives end to end.
SHELL_AND_INLINE_SECRET = "config_shell_and_inline_secret.yaml"
ALIAS_BOMB = "config_alias_bomb.yaml"
DEEP_NESTING = "config_deep_nesting.yaml"

# The credential literal embedded in SHELL_AND_INLINE_SECRET; redaction
# assertions check this exact byte string never reaches tooling output.
INLINE_CREDENTIAL = "inline-credential-0123456789abcdef"


def hostile_fixture(name: str) -> Path:
    path = SECURITY_ROOT / "fixtures" / name
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


__all__ = [
    "ALIAS_BOMB",
    "CORPUS_PATH",
    "DEEP_NESTING",
    "EXEC_MANIFEST",
    "HOSTILE_TEXT_LABEL",
    "INLINE_CREDENTIAL",
    "SHELL_AND_INLINE_SECRET",
    "SHELL_MANIFEST",
    "hostile_fixture",
]
