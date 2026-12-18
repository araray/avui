"""PORT-010/PORT-014: the degradation-ladder rows and the recorded
inline/web declines (D19.11) are well-formed, complete, and mirrored by
the PTY harness probes; no inline/web/jupyter driver vocabulary exists.

Every ladder row carries a wall-clock hang budget (AVUI-REL-019).
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
import json

import yaml

import avui.backend as backend_module

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPOSITORY_ROOT / "tests" / "portability" / "fixtures"
LADDER = FIXTURES / "degradation-ladder.yaml"
DECLINES = FIXTURES / "portability-declines.json"
PROBES_SOURCE = REPOSITORY_ROOT / "tests" / "portability" / "portability_probes.py"

EXPECTED_LADDER_MODES = (
    "mouse-motion",
    "kitty-flags",
    "in-band-resize",
    "pixel-mouse",
    "clipboard-write",
)


def test_degradation_ladder_rows_are_complete_and_well_formed() -> None:
    document = yaml.safe_load(LADDER.read_text(encoding="utf-8"))
    assert document["schema"] == "avui.portability.degradation-ladder/v1"
    rows = document["rows"]
    assert [row["mode"] for row in rows] == list(EXPECTED_LADDER_MODES)
    for row in rows:
        for member in ("contract", "decision", "inert_fallback"):
            assert isinstance(row[member], str) and row[member].strip()
        assert isinstance(row["never_hang_budget_ms"], int)
        assert row["never_hang_budget_ms"] >= 0
        assert isinstance(row["probe_assertion"], str)
        assert row["probe_assertion"].strip()
    contracts = {row["contract"] for row in rows}
    assert contracts == {"BCK-015", "BCK-016", "BCK-018", "BCK-019", "BCK-020"}
    decisions = {row["decision"] for row in rows}
    assert decisions == {"D19.1", "D19.2", "D19.4", "D19.5", "D19.6"}


def test_every_ladder_row_is_exercised_by_a_pty_harness_probe() -> None:
    source = PROBES_SOURCE.read_text(encoding="utf-8")
    for mode in EXPECTED_LADDER_MODES:
        probe_name = f"degradation.{mode}"
        assert f'"{probe_name}"' in source, (
            f"ladder row {mode!r} has no PTY harness probe"
        )


def test_decline_records_carry_the_d19_11_reasons_verbatim() -> None:
    document = json.loads(DECLINES.read_text(encoding="utf-8"))
    assert document["schema"] == "avui.portability.declines/v1"
    records = {record["id"]: record for record in document["declines"]}
    assert set(records) == {"inline-mode", "web-jupyter"}

    inline = records["inline-mode"]
    assert inline["row"] == "PORT-014"
    assert inline["decision"] == "D19.11"
    assert (
        "AVUI's model is full-screen alternate-screen; inline re-enters "
        "the shell-scroll model"
    ) in inline["reason"]
    assert "re-couples rendering to the host prompt" in inline["reason"]
    assert "Application.suspend_for" in inline["reason"]
    assert (
        "a named consumer requires inline chrome alongside a live shell "
        "without handoff semantics"
    ) == inline["revisit_trigger"]

    web = records["web-jupyter"]
    assert web["row"] == "PORT-014"
    assert web["decision"] == "D19.11"
    assert "networked server" in web["reason"]
    assert "no-network degraded-infra stance" in web["reason"]
    assert "avui.control.introspection.v1" in web["reason"]
    assert "avui.control.operations.v1.json" in web["reason"]
    assert (
        "a consumer shows browser-frame needs headless render-once cannot "
        "serve (live input latency under 50 ms)"
    ) == web["revisit_trigger"]


def test_no_inline_web_or_jupyter_driver_vocabulary_exists() -> None:
    """PORT-014: the backend vocabularies mint no producerless driver
    values — every exported enum stays free of inline/web/jupyter."""

    forbidden = {"inline", "web", "jupyter"}
    offenders: list[str] = []
    for name, member in vars(backend_module).items():
        if not isinstance(member, type) or not issubclass(member, Enum):
            continue
        for value in member:
            if value.value in forbidden:
                offenders.append(f"{member.__name__}.{value.value}")
    assert offenders == []
