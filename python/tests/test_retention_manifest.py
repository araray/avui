"""Bounded, manifest-tracked evidence retention (AVUI-TEST-054).

Every fixture exercises the retention store directly in ``tmp_path``: the
bounded cap, the persistent overflow counter, per-artifact requirement-ID
tags, and the never-silent audit of files against the manifest.
"""

from __future__ import annotations

import datetime as _datetime
import json
import re
from pathlib import Path
from typing import Any

import pytest

from avui.testing.retention import (
    DEFAULT_DIRECTORY,
    DEFAULT_KEEP,
    KINDS,
    MANIFEST_SCHEMA_ID,
    SCHEMA_ID,
    EvidenceStore,
    RetentionError,
    canonical_evidence_json,
    check_store,
    digest_payload,
    load_manifest,
    schema_document,
    schema_json,
    validate_evidence,
    validate_manifest,
)

_BASE = _datetime.datetime(2026, 1, 1, tzinfo=_datetime.timezone.utc)
_MAX_PAYLOAD_CHARS = 65536


def _retain_many(
    store: EvidenceStore,
    kind: str,
    count: int,
    *,
    base: _datetime.datetime = _BASE,
) -> list[Path]:
    return [
        store.retain(
            kind,
            requirement_ids=["AVUI-SEC-001"],
            payload=f"payload {index}",
            now=base + _datetime.timedelta(seconds=index),
        )
        for index in range(count)
    ]


def test_default_store_lives_under_gitignored_local() -> None:
    assert DEFAULT_DIRECTORY.startswith("local/")
    assert DEFAULT_KEEP == 32


def test_keep_validation_is_loud(tmp_path: Any) -> None:
    for bad in (True, 0, -1, "32"):
        with pytest.raises(
            RetentionError, match="^evidence retention must be a positive integer$"
        ):
            EvidenceStore(tmp_path / "store", keep=bad)
    with pytest.raises(
        RetentionError,
        match="^evidence retention exceeds the 4096-artifact ceiling$",
    ):
        EvidenceStore(tmp_path / "store", keep=4097)


def test_kind_validation_is_loud(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store")
    bad_kind = f"evidence kind must be one of {list(KINDS)}, got 'bogus'"
    with pytest.raises(
        RetentionError, match=f"^{re.escape(bad_kind)}$"
    ):
        store.retain("bogus", requirement_ids=["AVUI-SEC-001"], payload="x")
    with pytest.raises(
        RetentionError, match=f"^{re.escape(bad_kind)}$"
    ):
        store.prune("bogus")


def test_requirement_tags_are_validated_and_canonicalized(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store")
    with pytest.raises(
        RetentionError,
        match="^evidence artifacts must cite at least one requirement ID$",
    ):
        store.retain("security-probe", requirement_ids=[], payload="x")
    with pytest.raises(
        RetentionError,
        match="^requirement IDs must be canonical AVUI-AREA-NNN identifiers$",
    ):
        store.retain(
            "security-probe",
            requirement_ids=["AVUI-sec-1", "AVUI-SEC-001"],
            payload="x",
        )
    with pytest.raises(
        RetentionError,
        match="^evidence artifacts cite at most 64 requirement IDs$",
    ):
        store.retain(
            "security-probe",
            requirement_ids=[f"AVUI-SEC-{index:03d}" for index in range(65)],
            payload="x",
        )
    with pytest.raises(
        RetentionError, match="^evidence payload must be a string$"
    ):
        store.retain("security-probe", requirement_ids=["AVUI-SEC-001"], payload=b"x")
    with pytest.raises(
        RetentionError,
        match="^evidence description exceeds the 1024-character bound$",
    ):
        store.retain(
            "security-probe",
            requirement_ids=["AVUI-SEC-001"],
            payload="x",
            description="d" * 1025,
        )
    path = store.retain(
        "security-probe",
        requirement_ids=["AVUI-SEC-002", "AVUI-SEC-001", "AVUI-SEC-001"],
        payload="x",
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["requirement_ids"] == ["AVUI-SEC-001", "AVUI-SEC-002"]


def test_retention_is_bounded_and_overflow_is_counted(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store", keep=3)
    written = _retain_many(store, "security-probe", 5)
    retained = store.artifacts()
    assert len(retained) == 3
    assert [path.name for path in retained] == [
        "20260101T000002Z-security-probe-000002.json",
        "20260101T000003Z-security-probe-000003.json",
        "20260101T000004Z-security-probe-000004.json",
    ]
    assert all(path not in retained for path in written[:2])
    manifest = load_manifest(store.directory)
    assert manifest is not None
    assert manifest["overflow"] == 2
    assert manifest["seq"] == 5
    assert manifest["keep"] == 3
    assert [entry["path"] for entry in manifest["artifacts"]] == [
        "20260101T000004Z-security-probe-000004.json",
        "20260101T000003Z-security-probe-000003.json",
        "20260101T000002Z-security-probe-000002.json",
    ]
    assert store.prune("security-probe") == 0


def test_prune_reports_and_counts_evictions(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store", keep=2)
    _retain_many(store, "hostile-input", 2)
    assert store.prune("hostile-input") == 0
    _retain_many(store, "hostile-input", 3, base=_BASE + _datetime.timedelta(hours=1))
    assert len(store.artifacts()) == 2
    manifest = load_manifest(store.directory)
    assert manifest is not None
    assert manifest["overflow"] == 3


def test_kinds_retain_independently(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store", keep=2)
    for kind in KINDS:
        _retain_many(store, kind, 2)
    assert len(store.artifacts()) == 6
    manifest = load_manifest(store.directory)
    assert manifest is not None
    assert manifest["overflow"] == 0
    for kind in KINDS:
        assert sum(1 for e in manifest["artifacts"] if e["kind"] == kind) == 2


def test_manifest_tags_every_artifact(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store")
    for index, kind in enumerate(KINDS):
        store.retain(
            kind,
            requirement_ids=[f"AVUI-SEC-{index:03d}", "AVUI-SEC-001"],
            payload=f"payload {kind}",
            now=_BASE,
        )
    manifest = load_manifest(store.directory)
    assert manifest is not None
    for entry in manifest["artifacts"]:
        document = json.loads(
            (store.directory / entry["path"]).read_text(encoding="utf-8")
        )
        assert entry["requirement_ids"] == document["requirement_ids"]
        assert entry["requirement_ids"]


def test_payload_truncation_is_visible_never_silent(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store")
    path = store.retain(
        "hostile-input",
        requirement_ids=["AVUI-SEC-001"],
        payload="A" * (_MAX_PAYLOAD_CHARS + 4321),
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    assert len(document["payload"]) == _MAX_PAYLOAD_CHARS
    assert document["payload_truncated"] is True
    assert document["sha256"] == digest_payload(document["payload"])
    path = store.retain(
        "hostile-input",
        requirement_ids=["AVUI-SEC-001"],
        payload="small",
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["payload_truncated"] is False


def test_determinism_with_injected_clock(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store")
    first = store.retain(
        "security-probe",
        requirement_ids=["AVUI-SEC-001"],
        payload="fixed",
        now=_BASE,
    )
    second = store.retain(
        "security-probe",
        requirement_ids=["AVUI-SEC-001"],
        payload="fixed",
        now=_BASE,
    )
    assert first.name == "20260101T000000Z-security-probe-000000.json"
    assert second.name == "20260101T000000Z-security-probe-000001.json"
    for path in (first, second):
        assert path.read_bytes() == canonical_evidence_json(
            json.loads(path.read_text(encoding="utf-8"))
        ).encode("utf-8")
    reopened = EvidenceStore(store.directory)
    third = reopened.retain(
        "security-probe",
        requirement_ids=["AVUI-SEC-001"],
        payload="fixed",
        now=_BASE,
    )
    assert third.name == "20260101T000000Z-security-probe-000002.json"


def test_reopened_store_resyncs_its_cap(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store", keep=4)
    _retain_many(store, "minimized-crasher", 2)
    tighter = EvidenceStore(store.directory, keep=2)
    _retain_many(tighter, "minimized-crasher", 1, base=_BASE + _datetime.timedelta(hours=2))
    assert len(tighter.artifacts()) == 2
    manifest = load_manifest(store.directory)
    assert manifest is not None
    assert manifest["keep"] == 2
    assert manifest["overflow"] == 1


def test_corrupt_manifest_raises_on_retain(tmp_path: Any) -> None:
    directory = tmp_path / "store"
    directory.mkdir()
    (directory / "manifest.json").write_text(
        json.dumps({"schema": MANIFEST_SCHEMA_ID}), encoding="utf-8"
    )
    store = EvidenceStore(directory)
    with pytest.raises(RetentionError, match="^evidence manifest is corrupt: "):
        store.retain(
            "security-probe", requirement_ids=["AVUI-SEC-001"], payload="x"
        )
    assert load_manifest(directory) == {"schema": MANIFEST_SCHEMA_ID}


def test_check_store_requires_a_manifest(tmp_path: Any) -> None:
    issues = check_store(tmp_path / "absent")
    assert issues == [
        f"manifest: {(tmp_path / 'absent' / 'manifest.json')} "
        "is missing or unreadable"
    ]


def test_check_store_passes_on_a_clean_store(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store")
    _retain_many(store, "security-probe", 2)
    assert check_store(store.directory) == []


def test_check_store_flags_stray_and_missing_files(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store")
    retained = _retain_many(store, "security-probe", 2)
    stray = store.directory / "20260101T000005Z-security-probe-999999.json"
    stray.write_text("{}", encoding="utf-8")
    retained[0].unlink()
    issues = check_store(store.directory)
    assert f"stray: {stray.name} is retained on disk but not in the manifest" in (
        issues
    )
    assert (
        f"missing: {retained[0].name} is manifest-tracked but absent on disk"
        in issues
    )


def test_check_store_flags_untagged_and_tampered_artifacts(
    tmp_path: Any,
) -> None:
    store = EvidenceStore(tmp_path / "store")
    path = store.retain(
        "hostile-input",
        requirement_ids=["AVUI-SEC-001"],
        payload="original payload",
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    document["requirement_ids"] = []
    path.write_text(json.dumps(document), encoding="utf-8")
    issues = check_store(store.directory)
    assert (
        f"artifact {path.name}: requirement_ids: expected non-empty string array"
        in issues
    )
    document["requirement_ids"] = ["AVUI-SEC-001"]
    document["payload"] = "tampered payload"
    path.write_text(json.dumps(document), encoding="utf-8")
    issues = check_store(store.directory)
    assert (
        f"artifact {path.name}: payload digest mismatch (tampered?)" in issues
    )


def test_check_store_flags_manifest_tag_disagreement(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store")
    store.retain(
        "security-probe",
        requirement_ids=["AVUI-SEC-001"],
        payload="payload",
    )
    manifest = load_manifest(store.directory)
    assert manifest is not None
    manifest["artifacts"][0]["requirement_ids"] = ["AVUI-SEC-099"]
    (store.directory / "manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    issues = check_store(store.directory)
    assert (
        "manifest tags disagree with the artifact" in "; ".join(issues)
    )


def test_check_store_flags_over_cap_retention(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store", keep=3)
    _retain_many(store, "hostile-input", 3)
    manifest = load_manifest(store.directory)
    assert manifest is not None
    manifest["keep"] = 1
    (store.directory / "manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    issues = check_store(store.directory)
    assert (
        "retention: 3 hostile-input artifacts exceed the recorded cap of 1"
        in issues
    )


def test_validate_evidence_enforces_the_closed_shape() -> None:
    valid = {
        "schema": SCHEMA_ID,
        "kind": "security-probe",
        "requirement_ids": ["AVUI-SEC-001"],
        "payload": "payload",
        "payload_truncated": False,
        "sha256": digest_payload("payload"),
        "description": "",
        "source": "",
        "created_at": "20260101T000000Z",
    }
    assert validate_evidence(valid) == []
    wrong_schema = dict(valid, schema="avui.other/v1")
    assert validate_evidence(wrong_schema) == [
        "schema: expected 'avui.test-evidence/v1'"
    ]
    unknown_field = dict(valid, extra=True)
    assert validate_evidence(unknown_field) == [
        "document: unknown fields ['extra']"
    ]
    missing_field = {
        key: value for key, value in valid.items() if key != "source"
    }
    assert validate_evidence(missing_field) == [
        "document: missing fields ['source']",
        "source: expected string",
    ]
    assert validate_evidence(None) == ["document: expected object"]
    unsorted_ids = dict(valid, requirement_ids=["AVUI-SEC-002", "AVUI-SEC-001"])
    assert validate_evidence(unsorted_ids) == [
        "requirement_ids: expected sorted unique IDs"
    ]
    bad_grammar = dict(valid, requirement_ids=["AVUI-sec-1"])
    assert validate_evidence(bad_grammar) == [
        "requirement_ids: expected canonical AVUI-AREA-NNN IDs"
    ]
    lying_truncation_flag = dict(valid, payload_truncated=True)
    assert validate_evidence(lying_truncation_flag) == [
        "payload_truncated: truncated payloads must sit exactly at the "
        "65536-character bound"
    ]
    bad_digest = dict(valid, sha256="ZZZ")
    assert validate_evidence(bad_digest) == [
        "sha256: expected a 64-character hex digest"
    ]
    bad_stamp = dict(valid, created_at="2026-01-01T00:00:00Z")
    assert validate_evidence(bad_stamp) == [
        "created_at: expected a UTC YYYYMMDDTHHMMSSZ stamp"
    ]
    bad_kind = dict(valid, kind="kinda")
    assert validate_evidence(bad_kind) == [
        f"kind: expected one of {list(KINDS)}"
    ]
    bad_description = dict(valid, description="d" * 1025)
    assert validate_evidence(bad_description) == [
        "description: exceeds the 1024-character bound"
    ]


def test_validate_manifest_enforces_the_closed_shape(tmp_path: Any) -> None:
    store = EvidenceStore(tmp_path / "store")
    store.retain(
        "security-probe",
        requirement_ids=["AVUI-SEC-001"],
        payload="payload",
        now=_BASE,
    )
    manifest = load_manifest(store.directory)
    assert manifest is not None
    assert validate_manifest(manifest) == []
    assert validate_manifest(None) == ["manifest: expected object"]
    assert validate_manifest({"schema": MANIFEST_SCHEMA_ID}) == [
        "manifest: missing fields ['artifacts', 'keep', 'overflow', 'seq']",
        "keep: expected positive integer",
        "seq: expected non-negative integer",
        "overflow: expected non-negative integer",
        "artifacts: expected array",
    ]
    bad_keep = dict(manifest, keep=0)
    assert "keep: expected positive integer" in validate_manifest(bad_keep)
    huge_keep = dict(manifest, keep=4097)
    assert "keep: exceeds the 4096-artifact ceiling" in validate_manifest(
        huge_keep
    )
    bad_overflow = dict(manifest, overflow=-1)
    assert "overflow: expected non-negative integer" in validate_manifest(
        bad_overflow
    )
    unknown = dict(manifest, extra=1)
    assert validate_manifest(unknown) == ["manifest: unknown fields ['extra']"]
    bad_entry = dict(manifest, artifacts=[{"path": "note.txt"}])
    entry_failures = validate_manifest(bad_entry)
    assert any(
        failure.startswith("artifacts[0]: missing fields")
        for failure in entry_failures
    )
    assert (
        "artifacts[0].path: expected .json file name" in entry_failures
    )


def test_schema_document_is_self_consistent() -> None:
    document = schema_document()
    assert document["$id"] == SCHEMA_ID
    assert document["additionalProperties"] is False
    assert sorted(document["required"]) == sorted(set(document["properties"]))
    assert document["properties"]["kind"]["enum"] == list(KINDS)
    parsed = json.loads(schema_json())
    assert parsed["$id"] == SCHEMA_ID
