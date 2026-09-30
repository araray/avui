"""AC-13 wire parity: Python and C++ adapters answer one shared script.

Runs the committed wire scripts through both realizations (the Python
adapter in-process; the AVUI/C++ adapter through the compiled wire probe),
asserts the retained transcripts match the committed fixtures byte-for-
byte, and asserts every surviving difference is machine-declared with a
cause class and remediation horizon (AVUI-MCP-015). Any undeclared
divergence fails loudly here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from .parity import (
    DECLARED_DIFFERENCES,
    FIXTURES,
    cpp_transcript,
    diff_document,
    ensure_probe_binary,
    python_transcript,
    transcripts_bytes,
    wire_scripts,
)

from .parity import native_build_available

pytestmark = pytest.mark.skipif(
    not native_build_available(),
    reason=(
        "no adapters-enabled native build tree found; configure one "
        "(cmake -S . -B build-s6 -DCMAKE_BUILD_TYPE=Debug "
        "-DAVUI_BUILD_ADAPTERS=ON) to run the native wire-parity rows"
    ),
)

SCRIPTS = wire_scripts()


@pytest.fixture(scope="module")
def probe_binary() -> Path:
    return ensure_probe_binary()


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_transcripts_match_the_committed_fixtures(name: str) -> None:
    python_bytes, cpp_bytes, diff_bytes = transcripts_bytes(name)
    assert (FIXTURES / f"{name}.python.ndjson").read_bytes() == python_bytes
    assert (FIXTURES / f"{name}.cpp.ndjson").read_bytes() == cpp_bytes
    assert (FIXTURES / f"{name}.wire_diff.json").read_bytes() == diff_bytes


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_every_difference_is_declared(name: str, probe_binary: Path) -> None:
    document = diff_document(
        python_transcript(SCRIPTS[name]),
        cpp_transcript(SCRIPTS[name], probe_binary),
        script_name=name,
    )
    assert document["undeclaredCount"] == 0, json.dumps(document, indent=1)
    for difference in document["differences"]:
        assert difference["declared"] is True
        assert difference["semanticEqual"] is not None or (
            "error" in difference["path"]
        )


def test_declared_catalog_is_the_retained_record() -> None:
    # AC13-WD-2 was repaired 2026-29-09 — the C++ dispatcher now
    # contains snapshot revalidation into the structured
    # address.unresolvable outcome; only WD-1 survives in the register.
    assert [entry["id"] for entry in DECLARED_DIFFERENCES] == [
        "AC13-WD-1",
    ]
    for entry in DECLARED_DIFFERENCES:
        assert entry["cause"]
        assert entry["horizon"]
        assert entry["statement"]


def test_committed_wire_script_fixture_is_current() -> None:
    fixture = FIXTURES / "wire_scripts.json"
    expected = (
        json.dumps(
            {"schema": "avui.ac13-wire-script/v1", "scripts": SCRIPTS},
            ensure_ascii=False,
            indent=1,
            sort_keys=True,
        )
        + "\n"
    )
    assert fixture.read_text(encoding="utf-8") == expected


def test_record_counts_agree_per_script(probe_binary: Path) -> None:
    for name in sorted(SCRIPTS):
        python_records = python_transcript(SCRIPTS[name])
        cpp_records = cpp_transcript(SCRIPTS[name], probe_binary)
        assert len(python_records) == len(cpp_records) > 0, name
