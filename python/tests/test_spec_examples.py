"""Documentation examples stay executable and validating (AVUI-MAINT-003)."""

from __future__ import annotations

from pathlib import Path
import re

from avui.config import (
    SourceDocument,
    parse_app_source,
    validate_app_references,
    validate_app_registry,
    validate_app_semantics,
    validate_app_structure,
)
from avui.persistence import decode_snapshot


ROOT = Path(__file__).resolve().parents[2]
APPENDIX = ROOT / "docs" / "specs" / "16-appendices.md"
AGENT_PROFILE = ROOT / "docs" / "specs" / "09-agent-repl-profile.md"


def _worked_configuration_blocks() -> list[tuple[str, str]]:
    text = APPENDIX.read_text(encoding="utf-8")
    section = text.split("#### 17.3.1", 1)[1].split("#### 17.3.2", 1)[0]
    return re.findall(r"```(yaml|json)\n(.*?)```", section, re.DOTALL)


def _validate(block: str, source_name: str) -> SourceDocument:
    parsed = parse_app_source(block, source_name)
    diagnostics = list(parsed.diagnostics)
    document = parsed.document
    for validator in (
        validate_app_structure,
        validate_app_registry,
        validate_app_references,
        validate_app_semantics,
    ):
        if document is None:
            break
        result = validator(document)
        diagnostics.extend(result.diagnostics)
        document = result.document
    assert document is not None
    assert not diagnostics, [diagnostic.to_json() for diagnostic in diagnostics]
    return document


def test_appendix_worked_configurations_validate_and_pairs_are_identical() -> None:
    blocks = _worked_configuration_blocks()
    assert [kind for kind, _ in blocks] == ["yaml", "json"] * 4

    for index in range(0, len(blocks), 2):
        yaml_document = _validate(blocks[index][1], f"worked-{index // 2 + 1}.yaml")
        json_document = _validate(
            blocks[index + 1][1], f"worked-{index // 2 + 1}.json"
        )
        assert yaml_document.value == json_document.value


def test_agent_session_profile_example_is_a_valid_snapshot() -> None:
    text = AGENT_PROFILE.read_text(encoding="utf-8")
    block = text.split("**Schema 10.1", 1)[1].split("```json\n", 1)[1].split(
        "```", 1
    )[0]
    snapshot = decode_snapshot(block.encode(), expected_app="agent-console")
    fields = snapshot.sections["agent-session"].fields
    assert fields["layout"] == {
        "active_view": "main",
        "splits": [{"id": "main-split", "weights": [7, 3]}],
    }
    assert fields["viewport"] == {"anchor_block": 187, "following": True}
    assert fields["model"] == {
        "provider": "provider:agent_primary",
        "parameters": {"temperature": 0.2},
    }
