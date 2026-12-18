"""Shared snapshot envelope contract (AVUI-SER-001/005)."""

from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
import pytest
from typing import Callable, cast

from avui.persistence import (
    SNAPSHOT_SCHEMA,
    SnapshotEnvelope,
    SnapshotError,
    SnapshotErrorCode,
    SnapshotSection,
    decode_snapshot,
    encode_snapshot,
)


def _snapshot() -> SnapshotEnvelope:
    return SnapshotEnvelope(
        snapshot_id="snap-1",
        app="demo",
        created_ms=1,
        app_version="1.0.0",
        sections={
            "widgets": SnapshotSection(
                "avui.widgets/v1",
                1,
                {"count": 2, "label": "Olá", "ratio": 0.5},
            )
        },
    )


def _encoded_document() -> dict[str, object]:
    return cast(dict[str, object], json.loads(encode_snapshot(_snapshot())))


def _encode_document(document: object) -> bytes:
    return json.dumps(
        document,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode()


def test_snapshot_round_trips_as_canonical_integrity_checked_json() -> None:
    snapshot = _snapshot()
    encoded = encode_snapshot(snapshot)

    assert encoded == (
        b'{"$schema":"avui.snapshot/v1","app":"demo","app_version":"1.0.0",'
        b'"created_ms":1,"integrity":{"algorithm":"sha256","digest":'
        b'"sha256:5e141f19b660ff626b99fa226ab3452fb743feae8e9d253905004bc7ad4f9175"},'
        b'"sections":{"widgets":{"fields":{"count":2,"label":"Ol\xc3\xa1","ratio":0.5},'
        b'"schema":"avui.widgets/v1","version":1}},"snapshot_id":"snap-1"}'
    )
    decoded = decode_snapshot(encoded, expected_app="demo")
    assert decoded == snapshot
    assert decoded.digest == snapshot.digest


# Covers AVUI-CFG-032 (snapshot leg): avui.snapshot/v1 is its own
# JSON-only schema family, separate from avui.app/v1 configuration —
# the YAML payload below is rejected.
def test_snapshot_schema_artifact_is_shared_and_validates_output() -> None:
    root = Path(__file__).parents[2]
    shared = root / "schemas" / "avui.snapshot.v1.schema.json"
    packaged = root / "python" / "avui" / "schemas" / "avui.snapshot.v1.schema.json"
    assert shared.read_bytes() == packaged.read_bytes()
    schema = json.loads(shared.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(_encoded_document())
    assert schema["$id"] == SNAPSHOT_SCHEMA


def test_shared_snapshot_corpus_round_trips_byte_for_byte() -> None:
    corpus_path = Path(__file__).parents[2] / "tests" / "persistence" / "snapshot_v1.json"
    corpus = cast(dict[str, object], json.loads(corpus_path.read_bytes()))
    assert corpus["$schema"] == "avui.snapshot.conformance/v1"
    for raw_case in cast(list[object], corpus["valid"]):
        case = cast(dict[str, object], raw_case)
        encoded = cast(str, case["encoded"]).encode()
        decoded = decode_snapshot(encoded, expected_app=cast(str, case["expected_app"]))
        assert encode_snapshot(decoded) == encoded, case["name"]


def test_snapshot_constructor_copies_input_and_exposes_immutable_maps() -> None:
    fields: dict[str, object] = {"nested": {"value": 1}}
    sections = {"widgets": SnapshotSection("avui.widgets/v1", 1, fields)}
    snapshot = SnapshotEnvelope("snap-1", "demo", 1, "1.0.0", sections)
    fields["nested"] = {"value": 2}
    sections.clear()

    assert snapshot.to_json()["sections"] == {
        "widgets": {
            "schema": "avui.widgets/v1",
            "version": 1,
            "fields": {"nested": {"value": 1}},
        }
    }
    with pytest.raises(TypeError):
        snapshot.sections["other"] = SnapshotSection(  # type: ignore[index]
            "avui.other/v1", 1, {}
        )


def _change_app(value: dict[str, object]) -> None:
    value["app"] = "other"


def _tamper_with_count(value: dict[str, object]) -> None:
    sections = cast(dict[str, object], value["sections"])
    widgets = cast(dict[str, object], sections["widgets"])
    fields = cast(dict[str, object], widgets["fields"])
    fields["count"] = 3


@pytest.mark.parametrize(
    ("mutation", "code"),
    [
        (_change_app, SnapshotErrorCode.APP_MISMATCH),
        (_tamper_with_count, SnapshotErrorCode.INTEGRITY_MISMATCH),
    ],
)
def test_snapshot_rejects_wrong_app_and_tampering(
    mutation: Callable[[dict[str, object]], None], code: SnapshotErrorCode
) -> None:
    document = _encoded_document()
    mutation(document)
    with pytest.raises(SnapshotError) as caught:
        decode_snapshot(_encode_document(document), expected_app="demo")
    assert caught.value.code is code


@pytest.mark.parametrize(
    "payload",
    [
        b"app: demo\nsections: {}\n",
        b'{"$schema":"avui.snapshot/v1",',
        b'{"$schema":"avui.snapshot/v1","$schema":"avui.snapshot/v1"}',
        b"\xff",
    ],
)
def test_snapshot_rejects_yaml_malformed_duplicate_and_non_utf8(payload: bytes) -> None:
    with pytest.raises(SnapshotError) as caught:
        decode_snapshot(payload, expected_app="demo")
    assert caught.value.code is SnapshotErrorCode.MALFORMED_JSON


def test_snapshot_rejects_unknown_members_and_invalid_integrity_shape() -> None:
    document = _encoded_document()
    document["extra"] = True
    with pytest.raises(SnapshotError) as caught:
        decode_snapshot(_encode_document(document), expected_app="demo")
    assert caught.value.code is SnapshotErrorCode.INVALID_DOCUMENT

    document = _encoded_document()
    integrity = document["integrity"]
    assert isinstance(integrity, dict)
    integrity["algorithm"] = "md5"
    with pytest.raises(SnapshotError) as caught:
        decode_snapshot(_encode_document(document), expected_app="demo")
    assert caught.value.code is SnapshotErrorCode.INVALID_DOCUMENT


def test_snapshot_rejects_invalid_exact_json_and_bounds() -> None:
    with pytest.raises(SnapshotError):
        SnapshotSection("avui.widgets/v1", 1, {"value": math.nan})
    with pytest.raises(SnapshotError):
        SnapshotSection("avui.widgets/v1", 0, {})
    with pytest.raises(SnapshotError):
        SnapshotEnvelope("snap-1", "demo", -1, "1.0.0", {})
    with pytest.raises(SnapshotError):
        SnapshotSection("avui.widgets/v1", 1, {"value": 2**64})

    nested: object = None
    for _ in range(66):
        nested = [nested]
    with pytest.raises(SnapshotError):
        SnapshotSection("avui.widgets/v1", 1, {"nested": nested})


def test_snapshot_size_ceiling_is_enforced_before_and_after_serialization() -> None:
    encoded = encode_snapshot(_snapshot())
    with pytest.raises(SnapshotError) as caught:
        encode_snapshot(_snapshot(), max_bytes=len(encoded) - 1)
    assert caught.value.code is SnapshotErrorCode.OVERSIZE
    with pytest.raises(SnapshotError) as caught:
        decode_snapshot(encoded, expected_app="demo", max_bytes=len(encoded) - 1)
    assert caught.value.code is SnapshotErrorCode.OVERSIZE


def test_decoded_values_are_independent_of_the_json_document() -> None:
    document = _encoded_document()
    encoded = _encode_document(deepcopy(document))
    snapshot = decode_snapshot(encoded, expected_app="demo")
    sections = document["sections"]
    assert isinstance(sections, dict)
    sections.clear()
    assert "widgets" in snapshot.sections
