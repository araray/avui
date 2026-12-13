#!/usr/bin/env python3
"""AGT-035: the local release-gate runner (ADR-0012 — no CI).

DESIGN 20-next-extensions.md §D8 enumerates the release gates for the
versioned agent-UI profile; this runner executes them locally against a
fixture version, because the committed ``pyproject.toml`` keeps the
placeholder ``0.0.0`` on purpose and a placeholder must never promote
(AGT-033). The fixture version is stamped only into scratch builds by
``scripts/build_fixture_wheel.py``; the committed version is never
touched.

Gate legs, in execution order:

* ``fixture-build`` — reproducible fixture wheel + promotion
  verdicts: the fixture identity is promotable, the placeholder is
  rejected, the shipped ``avui.agent-profile/v1`` artifact inside the
  wheel agrees with the code's profile identity, consumer constraints
  stay unpublished for the placeholder, and every recorded deprecation
  carries a transition path keyed by the profile major/minor (D8 legs
  1 and 8);
* ``clean-install-probe`` — the wheel installs with its declared
  dependencies into a fresh virtual environment with the source
  directory absent; the ``avui version``/``avui profile`` probes run
  pipe-clean there, every shipped manifest/resource resolves through
  ``importlib.resources``, and CLI, probe, and package metadata
  agree on one identity (D8 leg 2);
* ``reference-programs`` — the five repository reference programs exit
  zero on the installed wheel (D8 leg 3);
* ``consumer-scenario`` — ``scripts/release_gate_consumer_scenario.py``
  on the installed wheel (D8 leg 4);
* ``pty-mode-restoration`` — ``scripts/release_gate_pty_case.py`` on
  the installed wheel, POSIX hosts (D8 leg 5);
* ``host-python-matrix`` — the supported host/Python matrix published
  explicitly: platform, the supported CPython window, the pinned
  Unicode dependency, the extras capability truth with its unsupported
  entries, and the declarative backend availability (D8 leg 6).

``--inject-failure <leg>`` exercises the hold mechanism (D8 leg 7):
the named leg's verdict is forced to failed after it runs, the default
Wairu backend switch is held (aggregate status ``blocked``, exit 1),
and the explicit local preview — one reference program run from the
source checkout, never the gated wheel — still runs and is reported
usable.

Exit codes: 0 = green (switch may proceed); 1 = blocked. A canonical
JSON report is written to ``--report`` (default
``python/dist/release-gates-report.json``, git-ignored build output)
and human lines go to stdout.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
PYTHON_ROOT = REPO_ROOT / "python"
SCRIPTS_ROOT = REPO_ROOT / "scripts"
EXAMPLES_ROOT = REPO_ROOT / "examples" / "reference"
DEFAULT_FIXTURE_VERSION = "0.1.0"
REPORT_SCHEMA = "avui.release-gates/v1"
AGENT_PROFILE_NAME = "avui.agent-ui/v1"

REFERENCE_PROGRAMS = (
    "agent_chat_harness/agent_chat_harness.py",
    "interactive_repl/interactive_repl.py",
    "approval_flow/approval_flow.py",
    "tool_inspector/tool_inspector.py",
    "diff_review/diff_review.py",
)

LEG_ORDER = (
    "fixture-build",
    "clean-install-probe",
    "reference-programs",
    "consumer-scenario",
    "pty-mode-restoration",
    "host-python-matrix",
)

# A wheel is produced by fixture-build; a clean environment is produced
# by clean-install-probe. Later legs name their prerequisites so a
# failed prerequisite skips (never cascades into errors).
PREREQUISITES = {
    "clean-install-probe": ("fixture-build",),
    "reference-programs": ("fixture-build", "clean-install-probe"),
    "consumer-scenario": ("fixture-build", "clean-install-probe"),
    "pty-mode-restoration": ("fixture-build", "clean-install-probe"),
}

def _expand_prerequisites(selected: list[str]) -> tuple[list[str], list[str]]:
    """Auto-add wheel/environment prerequisites to a leg subset.

    ``--legs consumer-scenario`` still needs a fixture wheel and a clean
    installed environment, so prerequisites join the run set
    automatically. The final verdict counts only the selected legs; the
    report records which legs were auto-added.
    """

    run = list(selected)
    added: list[str] = []
    for leg in LEG_ORDER:
        if leg not in run:
            continue
        for prerequisite in PREREQUISITES.get(leg, ()):
            if prerequisite not in run:
                run.append(prerequisite)
                added.append(prerequisite)
    ordered = [leg for leg in LEG_ORDER if leg in run]
    return ordered, added


_PROBE_RESOURCE_CODE = """
from importlib.metadata import version
from importlib.resources import files
import json

checks = {}
for package, resource in (
    ("avui", "api_surface.json"),
    ("avui", "avui.agent-profile.v1.json"),
    ("avui", "resources/i18n/avui.catalog.en.v1.json"),
    ("avui.schemas", "avui.control.operations.v1.json"),
):
    located = files(package).joinpath(resource)
    checks[resource] = located.is_file()
artifact = json.loads(
    files("avui").joinpath("avui.agent-profile.v1.json").read_text("utf-8")
)
print(json.dumps({
    "resources": checks,
    "metadataVersion": version("avui"),
    "artifactProfile": artifact["profile"],
    "artifactRevision": artifact["profileRevision"],
    "artifactVersion": artifact["distributionVersion"],
    "artifactIdentity": artifact["buildIdentity"],
}))
"""


def _child_environment(**extra: str) -> dict[str, str]:
    """A hermetic child env: no inherited override can skew a gate."""

    environment = dict(os.environ)
    for name in ("PYTHONPATH", "AVUI_DISTRIBUTION_VERSION", "AVUI_FIXTURE_VERSION"):
        environment.pop(name, None)
    environment.update(extra)
    return environment


def _run(
    arguments: list[str],
    *,
    cwd: Path,
    timeout: float,
    environment: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        arguments,
        cwd=str(cwd),
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
        check=False,
    )


def _passed(detail: dict[str, Any]) -> dict[str, Any]:
    return {"status": "passed", "detail": detail}


def _failed(detail: dict[str, Any]) -> dict[str, Any]:
    return {"status": "failed", "detail": detail}


def _skipped(reason: str) -> dict[str, Any]:
    return {"status": "skipped", "detail": {"reason": reason}}


class _GateContext:
    """Shared artifacts between legs (the wheel, the clean environment)."""

    def __init__(self, fixture_version: str) -> None:
        self.fixture_version = fixture_version
        self.work_root = Path(tempfile.mkdtemp(prefix="avui-release-gates-"))
        self.neutral_cwd = self.work_root / "neutral"
        self.neutral_cwd.mkdir()
        self.wheel: Path | None = None
        self.build_record: dict[str, Any] = {}
        self.venv_python: Path | None = None
        self.venv_bin_avui: Path | None = None

    def close(self) -> None:
        import shutil

        shutil.rmtree(self.work_root, ignore_errors=True)


def _leg_fixture_build(context: _GateContext) -> dict[str, Any]:
    """D8 legs 1 and 8: reproducible fixture build + promotion verdicts."""

    completed = _run(
        [
            sys.executable,
            str(SCRIPTS_ROOT / "build_fixture_wheel.py"),
            "--version",
            context.fixture_version,
            "--output-dir",
            str(context.work_root / "fixture"),
            "--json",
        ],
        cwd=REPO_ROOT,
        timeout=300,
        environment=_child_environment(),
    )
    if completed.returncode != 0:
        return _failed(
            {
                "step": "build_fixture_wheel",
                "exitCode": completed.returncode,
                "outputTail": completed.stdout[-2000:],
            }
        )
    record = json.loads(completed.stdout)
    context.wheel = Path(record["wheel"])
    context.build_record = record

    from avui._agent_profile import (
        ReleaseIdentityError,
        agent_ui_profile,
        assert_promotable_release,
        consumer_constraints_verdict,
    )

    try:
        assert_promotable_release(
            record["distributionVersion"], record["buildIdentity"]
        )
    except ReleaseIdentityError as error:
        return _failed(
            {"step": "fixture_not_promotable", "error": str(error)}
        )

    placeholder_rejected = False
    placeholder_reasons: list[str] = []
    try:
        assert_promotable_release("0.0.0", record["buildIdentity"])
    except ReleaseIdentityError as error:
        placeholder_rejected = True
        placeholder_reasons = list(error.context.get("reasons", []))
    if not placeholder_rejected or not any(
        "placeholder" in reason for reason in placeholder_reasons
    ):
        return _failed(
            {
                "step": "placeholder_must_never_promote",
                "reasons": placeholder_reasons,
            }
        )

    constraints_hold, hold_reason = consumer_constraints_verdict("0.0.0")
    constraints_publishable, publish_reason = consumer_constraints_verdict(
        record["distributionVersion"]
    )
    if constraints_hold or not constraints_publishable:
        return _failed(
            {
                "step": "consumer_constraints_publication",
                "placeholderHeld": constraints_hold,
                "fixturePublishable": constraints_publishable,
            }
        )

    # The shipped artifact inside the wheel must agree with the code's
    # profile identity and with the build record.
    import zipfile

    with zipfile.ZipFile(context.wheel) as archive:
        artifact = json.loads(
            archive.read("avui/avui.agent-profile.v1.json").decode("utf-8")
        )
    profile = agent_ui_profile()
    artifact_agrees = (
        artifact["profile"] == profile.profile_name
        and artifact["profileRevision"] == profile.profile_revision
        and artifact["distributionVersion"] == record["distributionVersion"]
        and artifact["buildIdentity"] == record["buildIdentity"]
    )
    if not artifact_agrees:
        return _failed({"step": "artifact_disagrees", "artifact": artifact})

    deprecations_ok, deprecations_note = _deprecations_transition_check()
    if not deprecations_ok:
        return _failed({"step": "deprecations_transition", "note": deprecations_note})

    return _passed(
        {
            "wheel": record["wheelName"],
            "distributionVersion": record["distributionVersion"],
            "buildIdentity": record["buildIdentity"],
            "byteReproducible": record["byteReproducible"],
            "contentReproducible": record["contentReproducible"],
            "placeholderRejected": True,
            "constraintsHeldForPlaceholder": hold_reason or True,
            "constraintsPublishableForFixture": True,
            "deprecations": deprecations_note,
        }
    )


def _deprecations_transition_check() -> tuple[bool, str]:
    """D8 leg 8: every deprecation carries a transition path.

    A deprecation entry is valid only when it names the symbol and
    carries a transition record keyed by the profile identity with a
    profile major/minor removal bound and a documented path. The list
    is empty today, so the check validates the mechanism and passes
    vacuously until the first real entry lands.
    """

    import tomllib

    policy = tomllib.loads(
        (PYTHON_ROOT / "api_surface_policy.toml").read_text(encoding="utf-8")
    )
    deprecations = policy.get("deprecations", [])
    for entry in deprecations:
        if not isinstance(entry, dict):
            return False, "deprecation entry is not a table"
        symbol = entry.get("symbol")
        if not isinstance(symbol, str) or not symbol:
            return False, "deprecation entry lacks its symbol"
        transition = entry.get("transition")
        if not isinstance(transition, dict):
            return False, f"deprecation {symbol!r} lacks a transition record"
        if transition.get("profile") != AGENT_PROFILE_NAME:
            return (
                False,
                f"deprecation {symbol!r} transition is not keyed by "
                f"the {AGENT_PROFILE_NAME} profile",
            )
        removed_in = transition.get("removedIn")
        if (
            not isinstance(removed_in, str)
            or not re.fullmatch(r"\d+\.\d+", removed_in)
        ):
            return (
                False,
                f"deprecation {symbol!r} removal bound is not a profile "
                "major.minor",
            )
        path = transition.get("path")
        if not isinstance(path, str) or not path:
            return (
                False,
                f"deprecation {symbol!r} has no documented transition path",
            )
    return (
        True,
        f"{len(deprecations)} recorded deprecations carry a "
        f"{AGENT_PROFILE_NAME}-keyed transition path",
    )


def _leg_clean_install_probe(context: _GateContext) -> dict[str, Any]:
    """D8 leg 2: clean environment, source absent, probes on pipes."""

    venv_dir = context.work_root / "clean-venv"
    created = _run(
        [sys.executable, "-m", "venv", str(venv_dir)],
        cwd=context.neutral_cwd,
        timeout=300,
        environment=_child_environment(),
    )
    if created.returncode != 0:
        return _failed(
            {
                "step": "venv_create",
                "exitCode": created.returncode,
                "outputTail": created.stdout[-2000:],
            }
        )
    venv_python = venv_dir / "bin" / "python"
    venv_avui = venv_dir / "bin" / "avui"

    installed = _run(
        [str(venv_python), "-m", "pip", "install", str(context.wheel)],
        cwd=context.neutral_cwd,
        timeout=600,
        environment=_child_environment(),
    )
    if installed.returncode != 0:
        return _failed(
            {
                "step": "pip_install",
                "exitCode": installed.returncode,
                "outputTail": installed.stdout[-3000:],
            }
        )
    context.venv_python = venv_python
    context.venv_bin_avui = venv_avui

    version_run = _run(
        [str(venv_avui), "version", "--format", "json"],
        cwd=context.neutral_cwd,
        timeout=120,
        environment=_child_environment(),
    )
    if version_run.returncode != 0:
        return _failed(
            {
                "step": "avui_version_json",
                "exitCode": version_run.returncode,
                "outputTail": version_run.stdout[-2000:],
            }
        )
    version_report = json.loads(version_run.stdout)

    profile_run = _run(
        [str(venv_avui), "profile", "--format", "json"],
        cwd=context.neutral_cwd,
        timeout=120,
        environment=_child_environment(),
    )
    if profile_run.returncode != 0:
        return _failed(
            {
                "step": "avui_profile_json",
                "exitCode": profile_run.returncode,
                "outputTail": profile_run.stdout[-2000:],
            }
        )
    profile_report = json.loads(profile_run.stdout)

    resources_run = _run(
        [str(venv_python), "-c", _PROBE_RESOURCE_CODE],
        cwd=context.neutral_cwd,
        timeout=120,
        environment=_child_environment(),
    )
    if resources_run.returncode != 0:
        return _failed(
            {
                "step": "resource_probe",
                "exitCode": resources_run.returncode,
                "outputTail": resources_run.stdout[-2000:],
            }
        )
    resources = json.loads(resources_run.stdout)

    record = context.build_record
    identity = version_report["identity"]
    agreement = {
        "versionIsFixture": (
            version_report["tool"]["version"] == record["distributionVersion"]
            and profile_report["distributionVersion"]
            == record["distributionVersion"]
            and resources["metadataVersion"] == record["distributionVersion"]
        ),
        "identityIsBuildRecord": (
            identity["buildIdentity"] == record["buildIdentity"]
            and profile_report["buildIdentity"] == record["buildIdentity"]
        ),
        "identityPromotable": (
            identity["status"] == "promotable" and identity["promotable"]
        ),
        "artifactAgreesWithCode": (
            resources["artifactProfile"] == profile_report["profile"]
            and resources["artifactRevision"]
            == profile_report["profileRevision"]
            and resources["artifactVersion"] == record["distributionVersion"]
            and resources["artifactIdentity"] == record["buildIdentity"]
        ),
        "manifestsResolvable": all(resources["resources"].values()),
        "answersNonEmpty": (
            bool(profile_report["widgets"])
            and bool(profile_report["operations"])
            and bool(profile_report["backends"])
        ),
    }
    if not all(agreement.values()):
        return _failed({"step": "identity_agreement", "checks": agreement})
    return _passed(
        {
            "distributionVersion": record["distributionVersion"],
            "buildIdentity": record["buildIdentity"],
            "widgets": len(profile_report["widgets"]),
            "operations": len(profile_report["operations"]),
            "backends": list(profile_report["backends"]),
            "resourcesResolved": sorted(resources["resources"]),
        }
    )


def _leg_reference_programs(context: _GateContext) -> dict[str, Any]:
    """D8 leg 3: the five reference programs on the installed wheel."""

    outcomes: dict[str, Any] = {}
    for relative in REFERENCE_PROGRAMS:
        program = EXAMPLES_ROOT / relative
        completed = _run(
            [str(context.venv_python), str(program)],
            cwd=context.neutral_cwd,
            timeout=300,
            environment=_child_environment(),
        )
        outcomes[relative] = {
            "exitCode": completed.returncode,
            "outputTail": completed.stdout[-500:],
        }
        if completed.returncode != 0:
            return _failed({"programs": outcomes})
    return _passed({"programs": {name: run["exitCode"] for name, run in outcomes.items()}})


def _leg_consumer_scenario(context: _GateContext) -> dict[str, Any]:
    """D8 leg 4: the consumer scenario on the installed wheel."""

    completed = _run(
        [
            str(context.venv_python),
            str(SCRIPTS_ROOT / "release_gate_consumer_scenario.py"),
        ],
        cwd=context.neutral_cwd,
        timeout=300,
        environment=_child_environment(),
    )
    if completed.returncode != 0:
        return _failed(
            {
                "exitCode": completed.returncode,
                "outputTail": completed.stdout[-3000:],
            }
        )
    summary = json.loads(completed.stdout)
    return _passed(
        {
            "checks": len(summary["checks"]),
            "streamingBatches": summary["streaming_batches"],
            "sequenceGaps": summary["sequence_gaps"],
            "laneCapacity": summary["lane_capacity"],
        }
    )


def _leg_pty_mode_restoration(context: _GateContext) -> dict[str, Any]:
    """D8 leg 5: the pseudo-terminal case on the installed wheel."""

    if os.name == "nt":
        return _skipped("POSIX-only leg; the Windows tiered/ConPTY suites cover it")
    completed = _run(
        [
            str(context.venv_python),
            str(SCRIPTS_ROOT / "release_gate_pty_case.py"),
        ],
        cwd=context.neutral_cwd,
        timeout=300,
        environment=_child_environment(),
    )
    if completed.returncode != 0:
        return _failed(
            {
                "exitCode": completed.returncode,
                "outputTail": completed.stdout[-3000:],
            }
        )
    summary = json.loads(completed.stdout)
    return _passed(
        {
            "checks": len(summary["checks"]),
            "termiosRestoredAfterForcedError": summary["checks"][
                "modes_restored_after_forced_error"
            ],
        }
    )


def _leg_host_python_matrix(context: _GateContext) -> dict[str, Any]:
    """D8 leg 6: the supported host/Python matrix, published explicitly."""

    from avui._agent_profile import BACKEND_AVAILABILITY
    from avui._extras import GATES, require_extra
    from avui.control.capabilities import SUPPORTED_CPYTHON_WINDOW
    from avui.errors import CapabilityError

    major, minor = sys.version_info[:2]
    window_ok = (3, 11) <= (major, minor) <= (3, 14)
    platform_key = os.name
    backends = BACKEND_AVAILABILITY.get(platform_key, ())
    backends_ok = bool(backends)
    if platform_key == "posix":
        from avui.backend.posix_terminal import PosixTerminalConfig

        backend_module_ok = PosixTerminalConfig is not None
    else:
        backend_module_ok = platform_key == "nt"

    try:
        import unicodedataplus

        unicode_version = unicodedataplus.unidata_version
    except ImportError:
        unicode_version = ""
    pinned_unicode_ok = unicode_version == "15.1.0"

    extras_matrix: dict[str, Any] = {}
    extras_ok = True
    for name in sorted(GATES):
        gate = GATES[name]
        if gate.implemented:
            try:
                require_extra(name)
                importable = True
            except CapabilityError:
                importable = False
            extras_ok = extras_ok and importable
        else:
            try:
                require_extra(name)
                reserved_holds = False
            except CapabilityError:
                reserved_holds = True
            extras_ok = extras_ok and reserved_holds
            importable = False
        extras_matrix[name] = {
            "implemented": gate.implemented,
            "importable": importable if gate.implemented else None,
            "unsupportedEntry": not gate.implemented,
        }

    detail = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "supportedCpythonWindow": SUPPORTED_CPYTHON_WINDOW,
        "hostInWindow": window_ok,
        "pinnedUnicode": {
            "required": "15.1.0",
            "available": unicode_version,
            "ok": pinned_unicode_ok,
        },
        "backends": {
            "platformKey": platform_key,
            "available": list(backends),
            "platformModuleImportable": backend_module_ok,
        },
        "extras": extras_matrix,
    }
    if not (window_ok and backends_ok and backend_module_ok and pinned_unicode_ok and extras_ok):
        return _failed(detail)
    return _passed(detail)


_LEGS = {
    "fixture-build": _leg_fixture_build,
    "clean-install-probe": _leg_clean_install_probe,
    "reference-programs": _leg_reference_programs,
    "consumer-scenario": _leg_consumer_scenario,
    "pty-mode-restoration": _leg_pty_mode_restoration,
    "host-python-matrix": _leg_host_python_matrix,
}


def _local_preview() -> dict[str, Any]:
    """D8 leg 7: the explicit local preview stays usable.

    One reference program runs from the source checkout (PYTHONPATH,
    never the gated wheel), so a developer can always preview locally
    while the default backend switch is held.
    """

    program = EXAMPLES_ROOT / "approval_flow" / "approval_flow.py"
    completed = _run(
        [sys.executable, str(program)],
        cwd=REPO_ROOT,
        timeout=300,
        environment=_child_environment(PYTHONPATH=str(PYTHON_ROOT)),
    )
    if completed.returncode != 0:
        return _failed(
            {
                "exitCode": completed.returncode,
                "outputTail": completed.stdout[-2000:],
            }
        )
    return _passed({"program": program.name})


def _run_legs(
    run: list[str],
    selected: list[str],
    context: _GateContext,
    inject_failure: str,
) -> tuple[dict[str, Any], bool]:
    results: dict[str, Any] = {}
    for leg in LEG_ORDER:
        if leg not in run:
            continue
        prerequisites = PREREQUISITES.get(leg, ())
        blocking = [
            name
            for name in prerequisites
            if results.get(name, {}).get("status") != "passed"
        ]
        if blocking:
            results[leg] = _skipped(
                f"prerequisite not green: {', '.join(blocking)}"
            )
            continue
        try:
            results[leg] = _LEGS[leg](context)
        except Exception as error:  # a gate leg must never crash the runner
            results[leg] = _failed(
                {"step": "leg_crashed", "error": f"{type(error).__name__}: {error}"}
            )
        if leg == inject_failure:
            previous = results[leg]
            results[leg] = {
                "status": "failed",
                "detail": {
                    "injected": True,
                    "verdictBeforeInjection": previous["status"],
                },
            }
    return results, all(
        results[leg]["status"] == "passed" for leg in selected
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--fixture-version",
        default=DEFAULT_FIXTURE_VERSION,
        help=f"fixture version for the gate build (default: {DEFAULT_FIXTURE_VERSION})",
    )
    parser.add_argument(
        "--legs",
        help="comma-separated subset of legs to gate (default: all); "
        "wheel/environment prerequisites run automatically",
    )
    parser.add_argument(
        "--inject-failure",
        choices=LEG_ORDER,
        help="force one leg's verdict to failed to exercise the "
        "backend-switch hold (D8 leg 7)",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=PYTHON_ROOT / "dist" / "release-gates-report.json",
        help="where the canonical JSON report lands",
    )
    args = parser.parse_args(argv)

    selected = (
        [name.strip() for name in args.legs.split(",") if name.strip()]
        if args.legs
        else list(LEG_ORDER)
    )
    unknown = [name for name in selected if name not in _LEGS]
    if unknown:
        parser.error(f"unknown legs: {', '.join(unknown)}")
    if args.inject_failure and args.inject_failure not in selected:
        parser.error(
            "--inject-failure must name a selected leg; add it to --legs"
        )

    started = time.monotonic()
    context = _GateContext(args.fixture_version)
    run, auto_added = _expand_prerequisites(selected)
    try:
        results, green = _run_legs(run, selected, context, args.inject_failure or "")
        preview = _local_preview()
    finally:
        context.close()

    status = "green" if green else "blocked"
    report = {
        "schema": REPORT_SCHEMA,
        "fixtureVersion": args.fixture_version,
        "legSelection": selected,
        "autoAddedPrerequisites": auto_added,
        "injectedFailure": args.inject_failure,
        "buildRecord": context.build_record,
        "legs": results,
        "localPreview": preview,
        "verdict": {
            "status": status,
            "defaultBackendSwitch": "clear-to-proceed"
            if green
            else "held",
        },
        "durationSeconds": round(time.monotonic() - started, 1),
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(report, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    for leg in LEG_ORDER:
        if leg not in results:
            continue
        outcome = results[leg]["status"]
        print(f"{outcome.upper():8} {leg}")
        if outcome == "failed":
            print(f"         detail: {json.dumps(results[leg]['detail'])}")
    print(f"{'PASSED' if preview['status'] == 'passed' else 'FAILED':8} local-preview")
    print(f"release gates: {status.upper()}", end="")
    if not green:
        print(" — default Wairu backend switch held", end="")
    print(f" (report: {args.report})")
    return 0 if green else 1


if __name__ == "__main__":
    raise SystemExit(main())
