"""Release-identity contract tests (AVUI-AGT-033; DESIGN 20-next §D8 legs 1+8).

The committed ``pyproject.toml`` keeps the placeholder ``0.0.0`` on
purpose; the promotion verdicts below prove tooling rejects it, that a
fixture-stamped version is the identity the gates accept, and that the
fixture mechanisms (environment override, fixture wheel) never touch the
committed version.
"""

from __future__ import annotations

from importlib.metadata import version as metadata_version
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType

import pytest

import avui
from avui._agent_profile import (
    AGENT_PROFILE_NAME,
    ReleaseIdentityError,
    assert_promotable_release,
    consumer_constraints_verdict,
    release_identity_verdict,
)
from avui._release_identity import (
    ENV_DISTRIBUTION_VERSION,
    ENV_FIXTURE_VERSION,
    PLACEHOLDER_VERSIONS,
    SOURCE_PLACEHOLDER_VERSION,
    distribution_version,
    fixture_version,
    has_local_segment,
    is_placeholder_version,
)

ROOT = Path(__file__).resolve().parents[2]
BUILDER_PATH = ROOT / "scripts" / "build_fixture_wheel.py"
GATES_PATH = ROOT / "scripts" / "release_gates.py"
PYPROJECT_PATH = ROOT / "python" / "pyproject.toml"

FIXTURE_IDENTITY = "sha256:fixture-evidence"


def _load_module(name: str, path: Path) -> ModuleType:
    specification = importlib.util.spec_from_file_location(name, path)
    assert specification is not None and specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    sys.modules[specification.name] = module
    specification.loader.exec_module(module)
    return module


def _scrub_fixture_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """No inherited override may skew an identity assertion."""

    monkeypatch.delenv(ENV_DISTRIBUTION_VERSION, raising=False)
    monkeypatch.delenv(ENV_FIXTURE_VERSION, raising=False)


def test_placeholder_is_the_only_ambiguous_version() -> None:
    assert PLACEHOLDER_VERSIONS == frozenset({"0.0.0"})
    assert SOURCE_PLACEHOLDER_VERSION == "0.0.0"
    assert is_placeholder_version("0.0.0")
    assert is_placeholder_version(" 0.0.0 ")
    assert is_placeholder_version("")
    assert not is_placeholder_version("0.1.0")
    assert has_local_segment("1.0.0+local")
    assert not has_local_segment("1.0.0")


@pytest.mark.parametrize(
    ("candidate", "build_identity", "status", "reasons"),
    [
        (
            "0.0.0",
            None,
            "placeholder",
            (
                "placeholder version '0.0.0' is ambiguous; release tooling "
                "must reject it for promoted builds",
                "no reproducible build identity is attached; release "
                "tooling must attach build metadata to promoted builds",
            ),
        ),
        (
            "0.0.0",
            FIXTURE_IDENTITY,
            "placeholder",
            (
                "placeholder version '0.0.0' is ambiguous; release tooling "
                "must reject it for promoted builds",
            ),
        ),
        (
            "1.0.0+local",
            FIXTURE_IDENTITY,
            "local",
            (
                "version '1.0.0+local' carries a PEP 440 local segment; "
                "local builds are installable but never promote",
            ),
        ),
        (
            "0.1.0",
            None,
            "unbuilt",
            (
                "no reproducible build identity is attached; release tooling "
                "must attach build metadata to promoted builds",
            ),
        ),
        ("0.1.0", FIXTURE_IDENTITY, "promotable", ()),
    ],
)
def test_release_identity_verdict_matrix(
    candidate: str,
    build_identity: str | None,
    status: str,
    reasons: tuple[str, ...],
) -> None:
    verdict = release_identity_verdict(candidate, build_identity)
    assert verdict.version == candidate
    assert verdict.build_identity == build_identity
    assert verdict.status == status
    assert verdict.promotable is (status == "promotable")
    assert verdict.reasons == reasons


def test_assert_promotable_release_rejects_the_placeholder() -> None:
    with pytest.raises(ReleaseIdentityError) as caught:
        assert_promotable_release("0.0.0", FIXTURE_IDENTITY)
    assert caught.value.code == "release.identity"
    assert caught.value.context["version"] == "0.0.0"
    assert caught.value.context["buildIdentity"] == FIXTURE_IDENTITY
    assert caught.value.context["reasons"] == [
        "placeholder version '0.0.0' is ambiguous; release tooling "
        "must reject it for promoted builds"
    ]
    assert_promotable_release("0.1.0", FIXTURE_IDENTITY)


def test_consumer_constraints_wait_for_a_versioned_release() -> None:
    placeholder_held, placeholder_reason = consumer_constraints_verdict("0.0.0")
    assert placeholder_held is False
    assert "not published" in placeholder_reason
    assert "placeholder" in placeholder_reason

    local_held, local_reason = consumer_constraints_verdict("1.0.0+local")
    assert local_held is False
    assert "not published" in local_reason
    assert "local" in local_reason

    released_ok, released_reason = consumer_constraints_verdict("0.1.0")
    assert released_ok is True
    assert released_reason == ""


def test_distribution_version_resolves_installed_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _scrub_fixture_environment(monkeypatch)
    assert distribution_version() == metadata_version("avui")
    # avui.__version__ is resolved once at import from the same source;
    # in the clean development environment the two agree.
    assert avui.__version__ == distribution_version()
    # A blank override is not an override.
    monkeypatch.setenv(ENV_DISTRIBUTION_VERSION, "")
    assert distribution_version() == metadata_version("avui")


def test_override_agrees_across_every_queryable_surface(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import avui.cli as cli

    _scrub_fixture_environment(monkeypatch)
    monkeypatch.setenv(ENV_DISTRIBUTION_VERSION, "9.9.9")
    assert distribution_version() == "9.9.9"
    assert avui.agent_ui_profile().distribution_version == "9.9.9"
    assert cli.main(["version", "--format", "json"]) == 0
    version_report = json.loads(capsys.readouterr().out)
    assert version_report["tool"]["version"] == "9.9.9"
    assert version_report["identity"]["version"] == "9.9.9"
    assert version_report["identity"]["status"] == "unbuilt"
    assert cli.main(["profile", "--format", "json"]) == 0
    profile_report = json.loads(capsys.readouterr().out)
    assert profile_report["distributionVersion"] == "9.9.9"
    # The override resolves per lookup and never rewrites package truth.
    monkeypatch.delenv(ENV_DISTRIBUTION_VERSION, raising=False)
    assert distribution_version() == metadata_version("avui")


def test_fixture_version_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    _scrub_fixture_environment(monkeypatch)
    assert fixture_version() == "0.1.0"
    monkeypatch.setenv(ENV_FIXTURE_VERSION, "2.3.4")
    assert fixture_version() == "2.3.4"


def test_committed_pyproject_keeps_exactly_one_placeholder_version() -> None:
    text = PYPROJECT_PATH.read_text(encoding="utf-8")
    assert text.count('version = "0.0.0"') == 1


def test_tree_digest_is_deterministic_and_ignores_noise(
    tmp_path: Path,
) -> None:
    builder = _load_module("_avui_fixture_wheel_builder", BUILDER_PATH)

    def make_tree(name: str) -> Path:
        tree = tmp_path / name / "python"
        (tree / "avui").mkdir(parents=True)
        (tree / "avui" / "code.py").write_text("x = 1\n", encoding="utf-8")
        (tree / "avui" / "data.json").write_text("{}", encoding="utf-8")
        return tree

    first = make_tree("a")
    second = make_tree("b")
    digest = builder._tree_digest(first)
    assert digest.startswith("sha256:")
    # Content-identical trees (different inodes and timestamps) agree.
    assert builder._tree_digest(second) == digest
    # One byte of content moves the digest.
    (second / "avui" / "code.py").write_text("x = 2\n", encoding="utf-8")
    assert builder._tree_digest(second) != digest
    # Compiled caches and the identity artifact never enter the digest.
    third = make_tree("c")
    cache = third / "avui" / "__pycache__"
    cache.mkdir()
    (cache / "mod.cpython-312.pyc").write_bytes(b"\x00")
    (third / builder.IDENTITY_RELATIVE).write_text("{}", encoding="utf-8")
    assert builder._tree_digest(third) == digest


def test_recorded_deprecations_carry_profile_keyed_transition_paths() -> None:
    gates = _load_module("_avui_release_gates_runner", GATES_PATH)
    ok, note = gates._deprecations_transition_check()
    assert ok is True
    assert "transition path" in note
    assert AGENT_PROFILE_NAME in note
