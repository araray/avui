"""Terminal-free agent-UI profile tests (AVUI-AGT-034; DESIGN 20-next §D8).

The one-call lookup must answer the six profile questions by aggregating
the existing manifests (no second catalog), must stay inert (no terminal,
no network, no optional engine, no backend/control import chain), and must
agree with the shipped strict catalogs so it can never drift.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

import avui
from avui import AgentUiProfile, agent_ui_profile
from avui._agent_profile import (
    AGENT_PROFILE_NAME,
    AGENT_PROFILE_REVISION,
    BACKEND_AVAILABILITY,
    ReleaseIdentityError,
)
from avui._release_identity import ENV_DISTRIBUTION_VERSION, ENV_FIXTURE_VERSION
from avui.cli import main as cli_main


def _scrub_fixture_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """No inherited override may skew a profile assertion."""

    monkeypatch.delenv(ENV_DISTRIBUTION_VERSION, raising=False)
    monkeypatch.delenv(ENV_FIXTURE_VERSION, raising=False)


def test_profile_answers_the_six_questions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _scrub_fixture_environment(monkeypatch)
    profile = agent_ui_profile()
    assert isinstance(profile, AgentUiProfile)
    # One: which profile identity governs this distribution?
    assert profile.profile_name == AGENT_PROFILE_NAME == "avui.agent-ui/v1"
    assert profile.profile_revision == AGENT_PROFILE_REVISION == 1
    # Two: which version and build identity does it carry? The source
    # checkout answers truthfully from package metadata.
    assert profile.distribution_version == avui.__version__
    assert profile.build_identity is None
    # Three/four: which widgets and public operations are supported?
    # The concrete per-run counts are recorded by the release-gate
    # report; the unit contract here is non-empty, duplicate-free
    # answers, with the exact contents pinned to the manifests by the
    # no-drift test below.
    assert profile.widgets
    assert len(profile.widgets) == len(set(profile.widgets))
    assert profile.operations
    assert len(profile.operations) == len(set(profile.operations))
    assert "model.export" in profile.operations
    # Five: which terminal backends are available, without importing one?
    assert profile.backends == BACKEND_AVAILABILITY[os.name]
    if os.name == "posix":
        assert profile.backends == ("headless", "ansi-vt", "curses")
    # Six: are queues bounded and cancellation supported?
    assert profile.bounded_queues is True
    assert profile.cancellation is True
    assert set(profile.to_json()) == {
        "profile",
        "profileRevision",
        "distributionVersion",
        "buildIdentity",
        "widgets",
        "operations",
        "backends",
        "boundedQueues",
        "cancellation",
    }


def test_profile_cannot_drift_from_its_manifests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _scrub_fixture_environment(monkeypatch)
    from avui.control.operation_catalog import operation_catalog
    from avui.registry import (
        builtin_command_registrations,
        core_widget_registrations,
    )

    profile = agent_ui_profile()
    assert set(profile.widgets) == {
        registration.name for registration in core_widget_registrations()
    }
    commands = {
        registration.name for registration in builtin_command_registrations()
    }
    catalog = set(operation_catalog().names)
    # The answer is the ordered union: a name shared between the
    # registries ("model.export") is reported once.
    assert set(profile.operations) == commands | catalog
    assert len(profile.operations) == len(commands | catalog)


def test_lookup_is_inert_no_terminal_no_optional_engine() -> None:
    """The probe itself imports only core manifest modules.

    The snapshot is taken after ``import avui`` so the measurement
    isolates the lookup, because the ``avui`` package import itself
    legitimately loads the full framework.
    """

    code = (
        "import json, sys\n"
        "import avui\n"
        "before = set(sys.modules)\n"
        "avui.agent_ui_profile()\n"
        "gained = sorted(set(sys.modules) - before)\n"
        "print(json.dumps(gained))\n"
    )
    environment = {
        name: value
        for name, value in os.environ.items()
        if name
        not in ("PYTHONPATH", ENV_DISTRIBUTION_VERSION, ENV_FIXTURE_VERSION)
    }
    completed = subprocess.run(
        [sys.executable, "-c", code],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout
    gained = json.loads(completed.stdout)
    avui_gained = [name for name in gained if name.startswith("avui")]
    assert avui_gained == [
        "avui.registry",
        "avui.schemas",
        "avui.widget_schemas",
    ]
    forbidden = {"termios", "curses", "tty", "pty", "socket", "ssl"}
    assert not [name for name in gained if name in forbidden]
    assert not [
        name
        for name in gained
        if name.startswith(("avui.backend", "avui.control"))
    ]


def test_cli_profile_probe_runs_on_pipes(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _scrub_fixture_environment(monkeypatch)
    assert cli_main(["profile", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == agent_ui_profile().to_json()

    assert cli_main(["profile"]) == 0
    text = capsys.readouterr().out
    profile = agent_ui_profile()
    assert (
        f"agent UI profile: {profile.profile_name} "
        f"(revision {profile.profile_revision})\n"
    ) in text
    assert f"distribution version: {profile.distribution_version}\n" in text
    assert "build identity: none\n" in text
    assert f"supported widgets: {len(profile.widgets)}\n" in text
    assert f"public operations: {len(profile.operations)}\n" in text
    assert f"terminal backends: {', '.join(profile.backends)}\n" in text
    assert "bounded queues: supported (test-backed)\n" in text
    assert "cancellation: supported (test-backed)\n" in text


def test_shipped_artifact_drives_identity_and_disagreement_fails_loudly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A built wheel's artifact is the identity truth; a wrong one is loud."""

    import avui._agent_profile as profile_module

    good = {
        "profile": AGENT_PROFILE_NAME,
        "profileRevision": AGENT_PROFILE_REVISION,
        "distributionVersion": "0.2.0",
        "buildIdentity": "sha256:wheel-evidence",
    }
    monkeypatch.setattr(
        profile_module, "_load_build_identity_document", lambda: dict(good)
    )
    profile = agent_ui_profile()
    assert profile.distribution_version == "0.2.0"
    assert profile.build_identity == "sha256:wheel-evidence"

    disagreements = (
        # wrong profile name
        {"profile": "avui.someone-else/v9", "profileRevision": 1,
         "distributionVersion": "0.2.0", "buildIdentity": "sha256:x"},
        # wrong revision
        {"profile": AGENT_PROFILE_NAME, "profileRevision": 7,
         "distributionVersion": "0.2.0", "buildIdentity": "sha256:x"},
        # missing identity fields
        {"profile": AGENT_PROFILE_NAME, "profileRevision": 1},
    )
    for document in disagreements:
        monkeypatch.setattr(
            profile_module,
            "_load_build_identity_document",
            lambda bound=document: dict(bound),
        )
        with pytest.raises(ReleaseIdentityError):
            agent_ui_profile()
