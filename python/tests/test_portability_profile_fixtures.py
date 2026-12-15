"""Shared per-profile expected-capability fixtures (AVUI-PORT-013).

Every fixture under ``tests/portability/fixtures/profiles/`` pins the
``avui.caps/v1`` answer the bundled profile DB (N-33) plus the
environment layer must produce, section by section. The same files are
consumed by the C++ mirror test, so a pinned-section failure here means
the two runtimes have drifted, not that one of them changed honestly.

The pin covers every profile section the two runtimes emit today. A
runtime may gain an *additive* profile section (as BCK-018's
``size_capabilities`` does); such a section is not a drift of any pinned
answer and is tolerated until both runtimes emit it — then the fixtures
are regenerated (tests/portability/generate_profile_fixtures.py) so the
corpus pins it too. Dropping or altering a pinned section always fails.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from avui.backend import (
    ActiveProbeResults,
    CapabilityProfile,
    DiscoveryOptions,
    TerminfoHints,
    apply_bundled_profile,
    discover_profile,
)
from avui.core import Size

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = REPOSITORY_ROOT / "tests" / "portability" / "fixtures" / "profiles"
FIXTURE_SCHEMA = "avui.portability.profile-fixture/v1"

# Every bundled profile-DB entry (N-33) must own a fixture so the discovery
# answer is pinned per profile, plus the degradation baseline and the
# hint-interaction pins.
PROFILE_DB_ENTRIES = frozenset(
    {
        "dumb",
        "xterm-256color",
        "screen-256color",
        "tmux-256color",
        "xterm",
        "rxvt",
        "linux",
        "vt100",
        "vt220",
    }
)
FIXTURE_NAMES = frozenset(
    PROFILE_DB_ENTRIES
    | {
        "unknown-terminal",
        "dumb-hints-degraded",
        "tmux-truecolor-hints",
        "xterm-utf8",
    }
)

_ENV_VARIABLES = {
    "term": "TERM",
    "colorterm": "COLORTERM",
    "term_program": "TERM_PROGRAM",
    "lang": "LANG",
}


def load_fixtures() -> list[tuple[str, dict[str, Any]]]:
    if not FIXTURES_DIR.is_dir():
        pytest.fail(f"missing fixture corpus directory {FIXTURES_DIR}")
    paths = sorted(FIXTURES_DIR.glob("*.json"))
    assert paths, "profile fixture corpus is empty"
    loaded: list[tuple[str, dict[str, Any]]] = []
    for path in paths:
        fixture = json.loads(path.read_text(encoding="utf-8"))
        loaded.append((path.stem, fixture))
    return loaded


FIXTURES = load_fixtures()


def request_environment(env: dict[str, Any]) -> dict[str, str]:
    environment: dict[str, str] = {}
    for key, variable in _ENV_VARIABLES.items():
        if key in env:
            environment[variable] = env[key]
    if env.get("no_color"):
        environment["NO_COLOR"] = "1"
    if env.get("clicolor_force"):
        environment["CLICOLOR_FORCE"] = "1"
    return environment


def discovered(fixture: dict[str, Any]) -> CapabilityProfile:
    request = fixture["request"]
    env = request["env"]
    return discover_profile(
        environment=request_environment(env),
        terminfo=TerminfoHints(),
        probes=ActiveProbeResults(),
        size=Size(request["size"]["width"], request["size"]["height"]),
        backend_name=request["backend_name"],
        backend_version=request["backend_version"],
        options=DiscoveryOptions(probe_timeout_ms=request["probe_timeout_ms"]),
    )


def test_fixture_corpus_covers_every_bundled_profile() -> None:
    names = {name for name, _fixture in FIXTURES}
    missing = sorted(PROFILE_DB_ENTRIES - names)
    assert not missing, f"bundled profile DB entries without fixtures: {missing}"
    baseline = names - FIXTURE_NAMES
    assert not baseline, f"unexpected non-DB fixtures present: {baseline}"


def section_subset(profile_json: dict[str, Any], sections: set[str]) -> dict[str, Any]:
    """The pinned projection of a serialized profile document."""
    return {section: profile_json[section] for section in sections}


@pytest.mark.parametrize("name,fixture", FIXTURES, ids=[n for n, _ in FIXTURES])
def test_fixture_pins_the_discovery_answer(name: str, fixture: dict[str, Any]) -> None:
    assert fixture["$schema"] == FIXTURE_SCHEMA
    assert fixture["name"] == name
    assert set(fixture) == {"$schema", "name", "request", "expected"}
    profile = discovered(fixture)
    observed = json.loads(profile.serialize())
    expected = fixture["expected"]
    pinned = set(expected)
    missing = sorted(pinned - set(observed))
    assert not missing, f"{name}: discovery dropped pinned sections {missing}"
    drifted = sorted(
        section for section in pinned if observed[section] != expected[section]
    )
    assert not drifted, f"{name}: discovery answer drifted in pinned sections {drifted}"
    # The pinned answer must itself be a strict-schema profile: reparsing it
    # and re-serializing must reproduce every pinned section verbatim.
    reparsed = json.loads(CapabilityProfile.from_json(expected).serialize())
    assert section_subset(reparsed, pinned) == section_subset(expected, pinned)


@pytest.mark.parametrize("name,fixture", FIXTURES, ids=[n for n, _ in FIXTURES])
def test_fixture_profile_db_layer_is_pinned(name: str, fixture: dict[str, Any]) -> None:
    env = fixture["request"]["env"]
    term = env.get("term", "")
    base = CapabilityProfile()
    _profile, applied = apply_bundled_profile(base, term)
    expected_profile_name = fixture["expected"]["terminal"]["profile"]
    if term in PROFILE_DB_ENTRIES:
        assert applied == term
        assert expected_profile_name == term
        assert "profile-db" in fixture["expected"]["discovery"]["sources"]
    else:
        assert applied is None
        assert expected_profile_name == ""
        assert "profile-db" not in fixture["expected"]["discovery"]["sources"]


def test_fixture_request_shape_is_closed() -> None:
    for name, fixture in FIXTURES:
        request = fixture["request"]
        assert set(request) == {
            "backend_name",
            "backend_version",
            "probe_timeout_ms",
            "size",
            "env",
        }, f"{name}: unexpected request keys"
        assert set(request["env"]) <= set(_ENV_VARIABLES) | {
            "no_color",
            "clicolor_force",
        }, f"{name}: unexpected env keys"
        assert set(request["size"]) == {"width", "height"}
