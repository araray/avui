"""Self-tests for the bounded local artifact directory."""

from __future__ import annotations

import hashlib
import json

import pytest

from framework.artifacts import BoundedArtifactDir
from framework.errors import ArtifactBudgetError


def test_write_text_tracks_size_and_digest(tmp_path):
    artifacts = BoundedArtifactDir(tmp_path / "artifacts")
    entry = artifacts.write_text("notes.txt", "hello\n")
    assert entry == {
        "name": "notes.txt",
        "bytes": 6,
        "sha256": f"sha256:{hashlib.sha256(b'hello\n').hexdigest()}",
    }
    assert artifacts.manifest == (entry,)
    assert (artifacts.root / "notes.txt").read_bytes() == b"hello\n"


def test_write_json_emits_canonical_json(tmp_path):
    artifacts = BoundedArtifactDir(tmp_path / "artifacts")
    artifacts.write_json("diff.json", {"b": 2, "a": 1})
    payload = (artifacts.root / "diff.json").read_text("utf-8")
    assert payload == '{"a":1,"b":2}\n'
    assert json.loads(payload)["a"] == 1


def test_unsafe_names_are_rejected(tmp_path):
    artifacts = BoundedArtifactDir(tmp_path / "artifacts")
    for name in ("../escape", "nested/name", ".hidden", "x" * 65, ""):
        with pytest.raises(ArtifactBudgetError):
            artifacts.write_text(name, "x")


def test_file_budget_is_enforced(tmp_path):
    artifacts = BoundedArtifactDir(tmp_path / "artifacts", max_files=2)
    artifacts.write_text("a.txt", "a")
    artifacts.write_text("b.txt", "b")
    with pytest.raises(ArtifactBudgetError, match="more than 2 files"):
        artifacts.write_text("c.txt", "c")


def test_byte_budget_is_enforced(tmp_path):
    artifacts = BoundedArtifactDir(tmp_path / "artifacts", max_bytes=10)
    artifacts.write_text("a.txt", "0123456789")
    with pytest.raises(ArtifactBudgetError, match="more than 10 bytes"):
        artifacts.write_text("b.txt", "x")


def test_invalid_budgets_are_rejected(tmp_path):
    with pytest.raises(ArtifactBudgetError):
        BoundedArtifactDir(tmp_path / "a", max_files=0)
    with pytest.raises(ArtifactBudgetError):
        BoundedArtifactDir(tmp_path / "b", max_bytes=0)
