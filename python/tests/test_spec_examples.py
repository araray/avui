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


ROOT = Path(__file__).resolve().parents[2]
APPENDIX = ROOT / "docs" / "specs" / "16-appendices.md"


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
