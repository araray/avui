#!/usr/bin/env python3
"""Regenerate the PORT-013 profile fixtures (AVUI-PORT-013).

Writes tests/portability/fixtures/profiles/<name>.json with the discovery
request (EnvHints vocabulary) and the expected avui.caps/v1 profile as
produced by the Python reference realization. The C++ mirror test proves
parity against the same files.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Import the repository's Python runtime (avui/ package), not a possibly
# stale installed copy.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))

from avui.backend import ActiveProbeResults, DiscoveryOptions, TerminfoHints, discover_profile  # noqa: E402
from avui.core import Size  # noqa: E402

HERE = Path(__file__).resolve().parent / "fixtures" / "profiles"

BACKEND = {"name": "fixture-probe", "version": "1.0"}
SIZE = {"width": 90, "height": 30}
PROBE_TIMEOUT_MS = 100

FIXTURES = {
    "dumb": {"term": "dumb"},
    "xterm-256color": {"term": "xterm-256color"},
    "screen-256color": {"term": "screen-256color"},
    "tmux-256color": {"term": "tmux-256color"},
    "xterm": {"term": "xterm"},
    "rxvt": {"term": "rxvt"},
    "linux": {"term": "linux"},
    "vt100": {"term": "vt100"},
    "vt220": {"term": "vt220"},
    "unknown-terminal": {"term": "new-terminal"},
    "dumb-hints-degraded": {
        "term": "dumb",
        "colorterm": "truecolor",
        "lang": "en_US.UTF-8",
        "clicolor_force": True,
    },
    "tmux-truecolor-hints": {
        "term": "tmux-256color",
        "colorterm": "truecolor",
        "lang": "en_US.UTF-8",
    },
    "xterm-utf8": {"term": "xterm", "lang": "en_US.UTF-8"},
}

ENV_KEYS = {
    "term": "TERM",
    "colorterm": "COLORTERM",
    "term_program": "TERM_PROGRAM",
    "lang": "LANG",
}

# Profile sections pinned by the fixture corpus: exactly the sections BOTH
# runtimes emit today (the C++ mirror test pins these per-section). An
# additive runtime section — BCK-018's size_capabilities is Python-only
# until its C++ mirror lands — is deliberately excluded here; once both
# runtimes emit it, add it to this set and regenerate.
PINNED_SECTIONS = {
    "$schema",
    "attributes",
    "backend",
    "color",
    "discovery",
    "input",
    "output",
    "size",
    "size_capabilities",
    "terminal",
    "unicode",
}


def request_environment(env: dict) -> dict[str, str]:
    environment: dict[str, str] = {}
    for key, variable in ENV_KEYS.items():
        if key in env:
            environment[variable] = env[key]
    if env.get("no_color"):
        environment["NO_COLOR"] = "1"
    if env.get("clicolor_force"):
        environment["CLICOLOR_FORCE"] = "1"
    return environment


def main() -> int:
    HERE.mkdir(parents=True, exist_ok=True)
    for name, env in sorted(FIXTURES.items()):
        profile = discover_profile(
            environment=request_environment(env),
            terminfo=TerminfoHints(),
            probes=ActiveProbeResults(),
            size=Size(**SIZE),
            backend_name=BACKEND["name"],
            backend_version=BACKEND["version"],
            options=DiscoveryOptions(probe_timeout_ms=PROBE_TIMEOUT_MS),
        )
        fixture = {
            "$schema": "avui.portability.profile-fixture/v1",
            "name": name,
            "request": {
                "backend_name": BACKEND["name"],
                "backend_version": BACKEND["version"],
                "probe_timeout_ms": PROBE_TIMEOUT_MS,
                "size": SIZE,
                "env": env,
            },
            "expected": {
                key: value
                for key, value in profile.to_json().items()
                if key in PINNED_SECTIONS
            },
        }
        path = HERE / f"{name}.json"
        path.write_text(
            json.dumps(fixture, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
