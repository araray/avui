"""Python safe-source parity tests for Table 8.8 stages 1-2."""

from __future__ import annotations

import json
from pathlib import Path

from avui.config import SourceLimits, load_app_source, parse_app_source


def codes(source: str) -> list[str]:
    return [item.code for item in parse_app_source(source, "test.yaml").diagnostics]


def test_yaml_and_json_produce_the_same_model() -> None:
    yaml_source = """
schema: avui.app/v1
application: {name: Demo, id: com.example.demo, profile: core}
settings: {target_fps: 30, enabled: true, unset: null}
"""
    json_source = json.dumps(
        {
            "schema": "avui.app/v1",
            "application": {
                "name": "Demo",
                "id": "com.example.demo",
                "profile": "core",
            },
            "settings": {"target_fps": 30, "enabled": True, "unset": None},
        }
    )
    yaml_result = parse_app_source(yaml_source, "app.yaml")
    json_result = parse_app_source(json_source, "app.json")
    assert yaml_result.ok
    assert json_result.ok
    assert yaml_result.document is not None
    assert json_result.document is not None
    assert yaml_result.document.value == json_result.document.value


def test_yaml_12_core_scalars_and_forced_strings_stay_distinct() -> None:
    result = parse_app_source(
        """
schema: avui.app/v1
legacy_yes: yes
legacy_on: ON
truth: TRUE
octal: 0o17
hex: 0x20
quoted: "true"
tagged: !!str false
"""
    )
    assert result.ok
    assert result.document is not None
    assert result.document.value == {
        "schema": "avui.app/v1",
        "legacy_yes": "yes",
        "legacy_on": "ON",
        "truth": True,
        "octal": 15,
        "hex": 32,
        "quoted": "true",
        "tagged": "false",
    }


def test_schema_identifier_is_required_and_never_inferred() -> None:
    assert codes("application: {}") == ["AVC-SCHEMA-MISSING"]
    assert codes("schema: avui.app/v2") == ["AVC-SCHEMA-UNKNOWN"]
    assert codes("[]") == ["AVC-SCHEMA-MISSING"]


def test_syntax_diagnostics_have_stable_shape_and_location() -> None:
    result = parse_app_source("schema: avui.app/v1\nbroken: [", "broken.yaml")
    assert result.document is None
    assert len(result.diagnostics) == 1
    diagnostic = result.diagnostics[0]
    assert diagnostic.code == "AVC-SYNTAX"
    assert diagnostic.location.file == "broken.yaml"
    assert diagnostic.location.line == 2
    assert set(diagnostic.to_json()) == {
        "code",
        "severity",
        "message",
        "location",
        "object_path",
        "suggestion",
        "import_chain",
    }


# Covers AVUI-CFG-005: the safe loader accepts only the YAML 1.2 core
# schema plus the registered !append tag; native object-construction
# tags (!python/object) are rejected, never evaluated.
def test_only_append_custom_tag_is_accepted() -> None:
    accepted = parse_app_source(
        "schema: avui.app/v1\nitems: !append [one, two]\n"
    )
    assert accepted.ok
    assert accepted.document is not None
    assert accepted.document.append_sequences == {"/items"}

    rejected = parse_app_source("schema: avui.app/v1\nvalue: !python/object x\n")
    assert "AVC-SYNTAX" in [item.code for item in rejected.diagnostics]

    wrong_shape = parse_app_source("schema: avui.app/v1\nvalue: !append nope\n")
    assert "AVC-SYNTAX" in [item.code for item in wrong_shape.diagnostics]


def test_explicit_core_tags_must_carry_core_values() -> None:
    invalid_bool = parse_app_source(
        "schema: avui.app/v1\nx-value: !!bool yes\n"
    )
    assert invalid_bool.diagnostics[0].code == "AVC-SYNTAX"
    assert "!!bool" in invalid_bool.diagnostics[0].message

    invalid_int = parse_app_source(
        "schema: avui.app/v1\nx-value: !!int not-a-number\n"
    )
    assert invalid_int.diagnostics[0].code == "AVC-SYNTAX"


def test_duplicate_non_scalar_and_recursive_alias_keys_are_rejected() -> None:
    duplicate = parse_app_source(
        "schema: avui.app/v1\napplication: {}\napplication: {}\n"
    )
    assert "AVC-SYNTAX" in [item.code for item in duplicate.diagnostics]
    non_scalar = parse_app_source("schema: avui.app/v1\n? [a, b]\n: value\n")
    assert "AVC-SYNTAX" in [item.code for item in non_scalar.diagnostics]
    recursive = parse_app_source(
        "schema: avui.app/v1\nloop: &loop [*loop]\n"
    )
    assert "AVC-SYNTAX" in [item.code for item in recursive.diagnostics]


def test_source_bounds_are_content_diagnostics() -> None:
    byte_limited = parse_app_source(
        "schema: avui.app/v1\n", limits=SourceLimits(max_bytes=4)
    )
    assert [item.code for item in byte_limited.diagnostics] == [
        "AVC-SOURCE-LIMIT"
    ]
    node_limited = parse_app_source(
        "schema: avui.app/v1\na: [1, 2, 3]\n",
        limits=SourceLimits(max_nodes=3),
    )
    assert "AVC-SOURCE-LIMIT" in [item.code for item in node_limited.diagnostics]
    depth_limited = parse_app_source(
        "schema: avui.app/v1\na: {b: {c: 1}}\n",
        limits=SourceLimits(max_depth=1),
    )
    assert "AVC-SOURCE-LIMIT" in [item.code for item in depth_limited.diagnostics]


def test_file_io_and_invalid_utf8_are_separated(tmp_path: Path) -> None:
    missing = load_app_source(tmp_path / "missing.yaml")
    assert missing.environment_error
    assert missing.diagnostics[0].code == "AVC-IO-READ"

    invalid = tmp_path / "invalid.yaml"
    invalid.write_bytes(b"schema: avui.app/v1\n\xff")
    decoded = load_app_source(invalid)
    assert not decoded.environment_error
    assert decoded.diagnostics[0].code == "AVC-SYNTAX"


def test_json_pointer_provenance_escapes_object_keys() -> None:
    result = parse_app_source(
        'schema: avui.app/v1\n"a/b~c": value\n', "source.yaml"
    )
    assert result.document is not None
    location = result.document.provenance["/a~1b~0c"]
    assert location.file == "source.yaml"
    assert location.line == 2
