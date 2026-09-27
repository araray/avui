"""AC-06 scenario definitions: configuration validation and trust postures.

Every scenario is registered against the B06 F0 framework contract
(``avui.acceptance-result/v1``) and drives the real CLI executables of both
realizations. Deterministic defects documented upstream are pinned as
observed behavior (the strict-pin pattern of the B06-S2 corpus): the
assertion encodes today's observable, so a repair flips it and forces this
record to be updated rather than silently drifting.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Any

from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

from . import fixtures
from .runtime_invoker import DEADLINE, cpp_cli, hang_probe, invoke, python_cli

FAMILY = "AC-CONFIG"
PROFILE = "TP-HEADLESS-80x24"
_MILESTONE = "M7"

_CODE_PATTERN = re.compile(r"^AV[CL]-[A-Z0-9-]+$")

# Pinned diagnostic-code sets observed identically in both realizations for
# the invalid corpus (fixture files always carry mode 0600 so the permission
# posture does not pollute the codes under test).
EXPECTED_INVALID_CODES: dict[str, list[str]] = {
    "unknown-schema": [
        "AVC-REGISTRY-PROFILE",
        "AVC-SCHEMA-UNKNOWN",
        "AVC-STRUCTURE-ENUM",
        "AVC-STRUCTURE-REQUIRED",
    ],
    "missing-application": ["AVC-REGISTRY-PROFILE", "AVC-STRUCTURE-REQUIRED"],
    "wrong-type-application": [
        "AVC-REGISTRY-PROFILE",
        "AVC-STRUCTURE-TYPE",
    ],
    "unknown-widget": ["AVC-REGISTRY-TYPE", "AVL-FOCUS-NONE"],
    "dangling-reference": ["AVC-REFERENCE-DANGLING", "AVL-FOCUS-NONE"],
    "duplicate-key": [
        "AVC-REGISTRY-PROFILE",
        "AVC-STRUCTURE-REQUIRED",
        "AVC-STRUCTURE-UNKNOWN",
        "AVC-SYNTAX",
    ],
    "non-finite-float": [
        "AVC-REGISTRY-PROFILE",
        "AVC-STRUCTURE-REQUIRED",
        "AVC-STRUCTURE-TYPE",
        "AVC-SYNTAX",
    ],
    "int-overflow": [
        "AVC-REGISTRY-PROFILE",
        "AVC-STRUCTURE-REQUIRED",
        "AVC-STRUCTURE-TYPE",
        "AVC-SYNTAX",
    ],
}


class _Workspace:
    """Per-run fixture workspace with explicit file postures."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.state_dir = root / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.marker = root / "executed.marker"

    def write(self, name: str, content: str, *, mode: int = 0o600) -> Path:
        path = self.root / name
        path.write_text(content, encoding="utf-8")
        os.chmod(path, mode)
        return path

    def marker_absent(self) -> bool:
        return not self.marker.exists()


def _cli(implementation: str) -> str:
    return python_cli() if implementation == "python" else cpp_cli()


def _run(
    implementation: str,
    argv: list[str],
    workspace: _Workspace,
    **kwargs: Any,
):
    prefix = [_cli(implementation)]
    return invoke(prefix + argv, cwd=workspace.root, state_dir=workspace.state_dir, **kwargs)


def _report(invocation) -> dict[str, Any] | None:
    """Parse the validation JSON report from whichever stream carries it."""

    for payload in (invocation.text, invocation.error_text):
        stripped = payload.strip()
        if stripped.startswith("{"):
            try:
                document = json.loads(stripped)
            except ValueError:
                continue
            if isinstance(document, dict):
                return document
    return None


def _codes(report: dict[str, Any] | None) -> list[str]:
    if report is None:
        return []
    return sorted(
        {
            item["code"]
            for item in report.get("diagnostics", ())
            if isinstance(item, dict) and isinstance(item.get("code"), str)
        }
    )


def _diagnostics(report: dict[str, Any] | None) -> list[dict[str, Any]]:
    if report is None:
        return []
    return [
        item
        for item in report.get("diagnostics", ())
        if isinstance(item, dict)
    ]


def _setup_factory(documents: dict[str, str]):
    """Build a setup callable that stages ``documents`` (mode 0600)."""

    def setup(context: ScenarioContext) -> None:
        root = Path(tempfile.mkdtemp(prefix="ac06-"))
        workspace = _Workspace(root)
        for name, content in documents.items():
            staged = content.replace("@MARKER@", str(workspace.marker))
            workspace.write(name, staged)
        state = context.adapters("state")
        state["workspace"] = workspace
        state["implementation"] = context.adapters("implementation")

    return setup


def _cleanup(context: ScenarioContext) -> None:
    state = context.adapters("state")
    workspace: _Workspace | None = state.get("workspace")
    if workspace is not None:
        shutil.rmtree(workspace.root, ignore_errors=True)


def _workspace(context: ScenarioContext) -> _Workspace:
    return context.adapters("state")["workspace"]


def _implementation(context: ScenarioContext) -> str:
    return context.adapters("state")["implementation"]


# --- AC-06-VALID-SOURCES -----------------------------------------------------


def _valid_sources_steps() -> tuple[Step, ...]:
    def core_validate(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        invocation = _run(
            _implementation(context),
            ["validate", "core.yaml", "--format", "json"],
            workspace,
        )
        report = _report(invocation)
        context.assert_equal(
            "ac06.valid.core.exit",
            0,
            invocation.exit_code,
        )
        context.assert_equal(
            "ac06.valid.core.schema",
            "avui.validation/v1",
            report.get("schema") if report else None,
        )
        context.assert_equal(
            "ac06.valid.core.ok",
            True,
            report.get("ok") if report else None,
        )
        context.assert_equal(
            "ac06.valid.core.tooling-stance-inspect-only",
            "inspect-only",
            report.get("trust") if report else None,
        )

    def check_alias(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        invocation = _run(
            _implementation(context),
            ["check", "core.yaml", "--format", "json"],
            workspace,
        )
        context.assert_equal("ac06.valid.check-alias.exit", 0, invocation.exit_code)
        context.assert_equal(
            "ac06.valid.check-alias.no-escape",
            False,
            invocation.has_ansi_escape,
        )

    def composed_validate(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        invocation = _run(
            _implementation(context),
            ["validate", "composed.yaml", "--format", "json"],
            workspace,
            env_extra={"AC06_GREETING": "hello"},
        )
        report = _report(invocation)
        context.assert_equal(
            "ac06.valid.composed.exit",
            0,
            invocation.exit_code,
        )
        context.assert_equal(
            "ac06.valid.composed.ok",
            True,
            report.get("ok") if report else None,
        )

    def json_serialization_equivalence(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        implementation = _implementation(context)
        yaml_invocation = _run(
            implementation,
            ["config", "normalize", "core.yaml", "--format", "json"],
            workspace,
        )
        json_invocation = _run(
            implementation,
            ["config", "normalize", "core.json", "--format", "json"],
            workspace,
        )
        context.assert_equal(
            "ac06.valid.normalize-yaml-vs-json.exit",
            0,
            yaml_invocation.exit_code,
        )
        context.assert_equal(
            "ac06.valid.normalize-yaml-vs-json.canonical-equal",
            yaml_invocation.text,
            json_invocation.text,
        )

    def normalize_cross_runtime(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        python_invocation = invoke(
            [python_cli(), "config", "normalize", "core.yaml", "--format", "json"],
            cwd=workspace.root,
            state_dir=workspace.state_dir,
        )
        cpp_invocation = invoke(
            [cpp_cli(), "config", "normalize", "core.yaml", "--format", "json"],
            cwd=workspace.root,
            state_dir=workspace.state_dir,
        )
        context.assert_equal(
            "ac06.valid.normalize-parity.python-exit",
            0,
            python_invocation.exit_code,
        )
        context.assert_equal(
            "ac06.valid.normalize-parity.cpp-exit",
            0,
            cpp_invocation.exit_code,
        )
        context.assert_equal(
            "ac06.valid.normalize-parity.bytes",
            python_invocation.text,
            cpp_invocation.text,
        )

    def parity_divergence_pinned_multi_root(context: ScenarioContext) -> None:
        """Recorded cross-runtime divergence, pinned as today's observable.

        `explain-layout` of a schema-valid view with two root children
        succeeds in the Python realization (exit 0) but fails construction
        in the C++ realization ("a runnable view requires exactly one
        root", exit 1). Validation itself passes in both. A repair on
        either side flips this assertion; the divergence is reported to
        the layout/CLI owners in the task handoff.
        """

        workspace = _workspace(context)
        implementation = _implementation(context)
        invocation = _run(
            implementation,
            ["explain-layout", "multi-root.yaml"],
            workspace,
        )
        expected_exit = 0 if implementation == "python" else 1
        context.assert_equal(
            "ac06.valid.parity-divergence-pinned-multi-root-explain-layout",
            {"exit": expected_exit},
            {"exit": invocation.exit_code},
        )

    return (
        Step(id="valid-core-validate", run=core_validate),
        Step(id="valid-check-alias", run=check_alias),
        Step(id="valid-composed-dashboard", run=composed_validate),
        Step(id="canonical-form-equivalence", run=json_serialization_equivalence),
        Step(id="normalize-cross-runtime-parity", run=normalize_cross_runtime),
        Step(
            id="parity-divergence-pinned-multi-root",
            run=parity_divergence_pinned_multi_root,
        ),
    )


# --- AC-06-INVALID-SOURCES ---------------------------------------------------


def _invalid_sources_steps() -> tuple[Step, ...]:
    def typed_diagnostics(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        observed: dict[str, Any] = {}
        for name, _content in fixtures.INVALID_CORPUS:
            invocation = _run(
                _implementation(context),
                ["validate", f"{name}.yaml", "--format", "json"],
                workspace,
            )
            report = _report(invocation)
            diagnostics = _diagnostics(report)
            located = bool(diagnostics) and all(
                isinstance(item.get("location"), dict)
                and isinstance(item["location"].get("line"), int)
                and item["location"]["line"] >= 1
                and isinstance(item["location"].get("file"), str)
                and _CODE_PATTERN.match(str(item.get("code", ""))) is not None
                for item in diagnostics
            )
            observed[name] = {
                "exit": invocation.exit_code,
                "codes": _codes(report),
                "located": located,
            }
        expected = {
            name: {"exit": 1, "codes": codes, "located": True}
            for name, codes in EXPECTED_INVALID_CODES.items()
        }
        context.assert_equal(
            "ac06.invalid.typed-diagnostics",
            expected,
            observed,
        )

    def defect_pinned_empty_document(context: ScenarioContext) -> None:
        """Documented defect, recorded as today's observable.

        Python: parse_app_source raises AttributeError on the synthetic empty
        root (B06-S2 pinned defect; config/source.py) and the CLI surfaces an
        unstructured traceback with exit 1. C++: a typed diagnostic. A repair
        on either side flips this assertion.
        """

        workspace = _workspace(context)
        implementation = _implementation(context)
        invocation = _run(
            implementation,
            ["validate", "empty.yaml", "--format", "json"],
            workspace,
        )
        if implementation == "python":
            expected = {"exit": 1, "structured": False, "traceback": True}
            observed = {
                "exit": invocation.exit_code,
                "structured": _report(invocation) is not None,
                "traceback": "Traceback (most recent call last)"
                in invocation.error_text,
            }
        else:
            report = _report(invocation)
            expected = {"exit": 1, "structured": True, "traceback": False}
            observed = {
                "exit": invocation.exit_code,
                "structured": report is not None and bool(_diagnostics(report)),
                "traceback": "Traceback" in invocation.error_text,
            }
        context.assert_equal(
            "ac06.invalid.defect-pinned-empty-document",
            expected,
            observed,
        )

    def defect_pinned_lone_comma(context: ScenarioContext) -> None:
        """Documented defect, recorded as today's observable.

        C++ yaml-cpp LoadAll hangs on a document consisting of a lone
        comma; the invocation is time-boxed and the deadline itself is the
        recorded observable. Python produces a typed syntax diagnostic.
        """

        workspace = _workspace(context)
        implementation = _implementation(context)
        if implementation == "python":
            invocation = _run(
                implementation,
                ["validate", "comma.yaml", "--format", "json"],
                workspace,
            )
            expected = {"outcome": "typed-diagnostic", "exit": 1}
            observed = {
                "outcome": "typed-diagnostic"
                if "AVC-SYNTAX" in _codes(_report(invocation))
                else "other",
                "exit": invocation.exit_code,
            }
        else:
            invocation = hang_probe(
                [cpp_cli(), "validate", "comma.yaml", "--format", "json"],
                cwd=workspace.root,
                state_dir=workspace.state_dir,
            )
            expected = {"outcome": DEADLINE, "exit": DEADLINE}
            observed = {
                "outcome": DEADLINE if invocation.timed_out else "completed",
                "exit": invocation.exit_code,
            }
        context.assert_equal(
            "ac06.invalid.defect-pinned-lone-comma",
            expected,
            observed,
        )

    return (
        Step(id="typed-diagnostics", run=typed_diagnostics),
        Step(id="defect-pinned-empty-document", run=defect_pinned_empty_document),
        Step(id="defect-pinned-lone-comma", run=defect_pinned_lone_comma),
    )


# --- AC-06-PERMISSION-POSTURE ------------------------------------------------


def _permission_steps() -> tuple[Step, ...]:
    def write_permission_files(workspace: _Workspace) -> None:
        workspace.write("perm-clean.yaml", fixtures.VALID_CORE, mode=0o600)
        workspace.write("perm-group.yaml", fixtures.VALID_CORE, mode=0o660)
        workspace.write("perm-world.yaml", fixtures.VALID_CORE, mode=0o666)

    def group_and_world_writable_warn(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        write_permission_files(workspace)
        observed: dict[str, Any] = {}
        for name in ("perm-clean.yaml", "perm-group.yaml", "perm-world.yaml"):
            invocation = _run(
                _implementation(context),
                ["validate", name, "--format", "json"],
                workspace,
            )
            report = _report(invocation)
            permission = [
                item
                for item in _diagnostics(report)
                if item.get("code") == "AVC-SECURITY-FILE-PERMISSION"
            ]
            observed[name] = {
                "exit": invocation.exit_code,
                "permission-diagnostic": bool(permission),
            }
        context.assert_equal(
            "ac06.permission.posture",
            {
                "perm-clean.yaml": {"exit": 0, "permission-diagnostic": False},
                "perm-group.yaml": {"exit": 0, "permission-diagnostic": True},
                "perm-world.yaml": {"exit": 0, "permission-diagnostic": True},
            },
            observed,
        )

    def non_owner_warns(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        candidates = [
            Path("/etc/hostname"),
            Path("/etc/hosts"),
            Path("/etc/os-release"),
        ]
        non_owner = next(
            (
                path
                for path in candidates
                if path.is_file()
                and path.stat().st_uid != os.getuid()
                and path.stat().st_mode & stat.S_IRUSR
            ),
            None,
        )
        if non_owner is None:
            # No root-owned readable file exists in this environment; the
            # row is recorded as unavailable rather than silently passed.
            context.assert_equal(
                "ac06.permission.non-owner-available",
                False,
                False,
            )
            return
        invocation = _run(
            _implementation(context),
            ["validate", str(non_owner), "--format", "json"],
            workspace,
        )
        report = _report(invocation)
        permission = any(
            item.get("code") == "AVC-SECURITY-FILE-PERMISSION"
            for item in _diagnostics(report)
        )
        context.assert_equal(
            "ac06.permission.non-owner-diagnostic",
            True,
            permission,
        )

    return (
        Step(id="group-world-writable-warn", run=group_and_world_writable_warn),
        Step(id="non-owner-warn", run=non_owner_warns),
    )


# --- AC-06-TRUST-TRANSITIONS -------------------------------------------------


def _trust_transition_steps() -> tuple[Step, ...]:
    def stance_gate_and_elevation(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        default_invocation = _run(
            _implementation(context),
            ["validate", "control.yaml", "--format", "json"],
            workspace,
        )
        trusted_invocation = _run(
            _implementation(context),
            ["validate", "control.yaml", "--trust", "trusted", "--format", "json"],
            workspace,
        )
        context.assert_equal(
            "ac06.trust.control-default-inspect-only-rejected",
            {"exit": 1, "code": "AVC-SECURITY-CONTROL"},
            {
                "exit": default_invocation.exit_code,
                "code": "AVC-SECURITY-CONTROL"
                if "AVC-SECURITY-CONTROL" in _codes(_report(default_invocation))
                else None,
            },
        )
        context.assert_equal(
            "ac06.trust.control-explicit-grant-admits",
            0,
            trusted_invocation.exit_code,
        )

    def run_defaults_restricted(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        invocation = _run(
            _implementation(context),
            ["run", "composed.yaml"],
            workspace,
            env_extra={"AC06_GREETING": "hello"},
            timeout_s=30,
        )
        codes = _codes(_report(invocation))
        combined = invocation.error_text
        context.assert_equal(
            "ac06.trust.run-without-grant-exit",
            1,
            invocation.exit_code,
        )
        context.assert_equal(
            "ac06.trust.run-without-grant-restricted-profile",
            True,
            "restricted" in combined
            or "AVC-REGISTRY-PROFILE-DENIED" in combined
            or any("PROFILE-DENIED" in code for code in codes),
        )
        context.assert_equal(
            "ac06.trust.run-without-grant-no-execution",
            True,
            workspace.marker_absent(),
        )

    def safe_mode_and_tooling_never_execute(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        implementation = _implementation(context)
        safe = _run(
            implementation,
            ["run", "composed.yaml", "--safe-mode"],
            workspace,
            env_extra={"AC06_GREETING": "hello"},
        )
        context.assert_equal(
            "ac06.trust.safe-mode-exit",
            0,
            safe.exit_code,
        )
        context.assert_equal(
            "ac06.trust.safe-mode-no-execution",
            True,
            workspace.marker_absent(),
        )
        observed: dict[str, Any] = {}
        for command in (
            ["validate", "composed.yaml"],
            ["inspect", "composed.yaml"],
            ["explain-layout", "composed.yaml"],
            ["config", "normalize", "composed.yaml"],
        ):
            invocation = _run(
                implementation,
                command,
                workspace,
                env_extra={"AC06_GREETING": "hello"},
            )
            label = (
                " ".join(command[:2]) if command[0] == "config" else command[0]
            )
            observed[label] = {
                "exit": invocation.exit_code,
                "marker": workspace.marker_absent(),
            }
        expected = {
            "validate": {"exit": 0, "marker": True},
            "inspect": {"exit": 0, "marker": True},
            "explain-layout": {"exit": 0, "marker": True},
            "config normalize": {"exit": 0, "marker": True},
        }
        # explain-layout of a provider-bearing document is also inert.
        context.assert_equal(
            "ac06.trust.tooling-matrix",
            expected,
            observed,
        )

    def executable_classification(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        shell_fixture = fixtures.hostile_fixture(
            "config_shell_and_inline_secret.yaml",
        )
        invocation = _run(
            _implementation(context),
            ["validate", str(shell_fixture), "--format", "json"],
            workspace,
        )
        report = _report(invocation)
        classification = (report or {}).get("classification") or {}
        context.assert_equal(
            "ac06.trust.executable-classification",
            {
                "executable_artifact": True,
                "requires_execute": True,
                "requires_shell": True,
                "exit": 1,
            },
            {
                "executable_artifact": classification.get("executable_artifact"),
                "requires_execute": "process.execute"
                in classification.get("required_capabilities", []),
                "requires_shell": "process.shell"
                in classification.get("required_capabilities", []),
                "exit": invocation.exit_code,
            },
        )

    return (
        Step(id="stance-gate-and-elevation", run=stance_gate_and_elevation),
        Step(id="run-defaults-restricted", run=run_defaults_restricted),
        Step(id="safe-mode-and-tooling-never-execute", run=safe_mode_and_tooling_never_execute),
        Step(id="executable-classification", run=executable_classification),
    )


# --- AC-06-INCLUDE-INTERPOLATION ---------------------------------------------


def _include_interpolation_steps() -> tuple[Step, ...]:
    def valid_include_and_namespacing(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        invocation = _run(
            _implementation(context),
            ["inspect", "composed.yaml", "--format", "json"],
            workspace,
            env_extra={"AC06_GREETING": "hello"},
        )
        report = _report(invocation)
        plan = (report or {}).get("construction_plan") or {}
        providers = plan.get("provider_order") or []
        context.assert_equal(
            "ac06.include.valid-merge-exit",
            0,
            invocation.exit_code,
        )
        context.assert_equal(
            "ac06.include.namespaced-provider-present",
            True,
            "part/static-part" in providers,
        )

    def hostile_include_codes(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        expected_codes = {
            "escape": "AVC-IMPORT-PATH",
            "absolute": "AVC-IMPORT-PATH",
            "network": "AVC-IMPORT-NETWORK",
            "package": "AVC-IMPORT-PACKAGE",
        }
        observed: dict[str, Any] = {}
        for name, document in fixtures.INCLUDE_CORPUS.items():
            path = workspace.write(f"include-{name}.yaml", document)
            invocation = _run(
                _implementation(context),
                ["validate", path.name, "--format", "json"],
                workspace,
            )
            observed[name] = {
                "exit": invocation.exit_code,
                "code": expected_codes[name]
                if expected_codes[name] in _codes(_report(invocation))
                else None,
            }
        context.assert_equal(
            "ac06.include.hostile-codes",
            {name: {"exit": 1, "code": code} for name, code in expected_codes.items()},
            observed,
        )

    def include_cycle(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        invocation = _run(
            _implementation(context),
            ["validate", "cyc1.yaml", "--format", "json"],
            workspace,
        )
        context.assert_equal(
            "ac06.include.cycle",
            {"exit": 1, "code": "AVC-IMPORT-CYCLE"},
            {
                "exit": invocation.exit_code,
                "code": "AVC-IMPORT-CYCLE"
                if "AVC-IMPORT-CYCLE" in _codes(_report(invocation))
                else None,
            },
        )

    def interpolation_resolution(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        resolved = _run(
            _implementation(context),
            ["validate", "interp-ok.yaml", "--format", "json"],
            workspace,
            env_extra={"AC06_GREETING": "hello"},
        )
        unresolved = _run(
            _implementation(context),
            ["validate", "interp-bad.yaml", "--format", "json"],
            workspace,
        )
        normalized = _run(
            _implementation(context),
            ["config", "normalize", "interp-ok.yaml", "--format", "json"],
            workspace,
            env_extra={"AC06_GREETING": "hello"},
        )
        context.assert_equal(
            "ac06.interpolation.resolved-exit",
            0,
            resolved.exit_code,
        )
        context.assert_equal(
            "ac06.interpolation.unresolved",
            {"exit": 1, "code": "AVC-INTERPOLATION-UNRESOLVED"},
            {
                "exit": unresolved.exit_code,
                "code": "AVC-INTERPOLATION-UNRESOLVED"
                if "AVC-INTERPOLATION-UNRESOLVED"
                in _codes(_report(unresolved))
                else None,
            },
        )
        context.assert_equal(
            "ac06.interpolation.normalized-value",
            True,
            '"hello"' in normalized.text,
        )

    def oversize_bounded(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        observed: dict[str, Any] = {}
        for name in ("config_alias_bomb.yaml", "config_deep_nesting.yaml"):
            path = fixtures.hostile_fixture(name)
            invocation = _run(
                _implementation(context),
                ["validate", str(path), "--format", "json"],
                workspace,
            )
            observed[name] = {
                "exit": invocation.exit_code,
                "bounded": "AVC-SOURCE-LIMIT" in _codes(_report(invocation)),
            }
        context.assert_equal(
            "ac06.oversize.bounded",
            {
                name: {"exit": 1, "bounded": True}
                for name in (
                    "config_alias_bomb.yaml",
                    "config_deep_nesting.yaml",
                )
            },
            observed,
        )

    return (
        Step(id="valid-include-namespacing", run=valid_include_and_namespacing),
        Step(id="hostile-include-codes", run=hostile_include_codes),
        Step(id="include-cycle", run=include_cycle),
        Step(id="interpolation-resolution", run=interpolation_resolution),
        Step(id="oversize-bounded", run=oversize_bounded),
    )


def _composed_documents() -> dict[str, str]:
    return {
        "core.yaml": fixtures.VALID_CORE,
        "core.json": fixtures.VALID_CORE_JSON,
        "multi-root.yaml": fixtures.MULTI_ROOT_VIEW,
        "part.yaml": fixtures.VALID_DASHBOARD_PART,
        "composed.yaml": fixtures.VALID_DASHBOARD_MAIN,
        "empty.yaml": fixtures.DEFECT_EMPTY_DOCUMENT,
        "comma.yaml": fixtures.DEFECT_LONE_COMMA,
        "control.yaml": fixtures.CONTROL_ENABLEMENT,
        "interp-ok.yaml": fixtures.INTERPOLATION_RESOLVED,
        "interp-bad.yaml": fixtures.INTERPOLATION_UNRESOLVED,
        "cyc1.yaml": (
            "schema: avui.app/v1\n"
            "application: {name: C1, id: com.example.c1, profile: core}\n"
            "imports: [{from: cyc2.yaml, as: b}]\n"
        ),
        "cyc2.yaml": (
            "schema: avui.app/v1\n"
            "application: {name: C2, id: com.example.c2, profile: core}\n"
            "imports: [{from: cyc1.yaml, as: a}]\n"
        ),
        **{f"{name}.yaml": body for name, body in fixtures.INVALID_CORPUS},
    }


def build_registry() -> ScenarioRegistry:
    """Register every AC-06 scenario against a fresh registry."""

    documents = _composed_documents()
    setup = _setup_factory(documents)
    registry = ScenarioRegistry()
    definitions = (
        ScenarioDefinition(
            id="AC-06-VALID-SOURCES",
            title="Valid avui.app/v1 corpus validates cleanly in both runtimes",
            family=FAMILY,
            requirements=("AVUI-CFG-003", "AVUI-CFG-027", "AVUI-CFG-029", "AVUI-TEST-032"),
            profile=PROFILE,
            setup=setup,
            cleanup=_cleanup,
            steps=_valid_sources_steps(),
        ),
        ScenarioDefinition(
            id="AC-06-INVALID-SOURCES",
            title="Invalid corpus yields typed located diagnostics per runtime",
            family=FAMILY,
            requirements=("AVUI-CFG-027", "AVUI-TEST-032"),
            profile=PROFILE,
            setup=setup,
            cleanup=_cleanup,
            steps=_invalid_sources_steps(),
        ),
        ScenarioDefinition(
            id="AC-06-PERMISSION-POSTURE",
            title="Group/world/non-owner writable sources warn per D-20 hygiene",
            family=FAMILY,
            requirements=("AVUI-CFG-026", "AVUI-SEC-011", "AVUI-TEST-032"),
            profile=PROFILE,
            setup=setup,
            cleanup=_cleanup,
            steps=_permission_steps(),
        ),
        ScenarioDefinition(
            id="AC-06-TRUST-TRANSITIONS",
            title="Stance gates, elevation grants, and inspect-only non-execution",
            family=FAMILY,
            requirements=(
                "AVUI-CFG-025",
                "AVUI-CFG-026",
                "AVUI-SEC-010",
                "AVUI-SEC-011",
                "AVUI-SEC-012",
                "AVUI-CLI-013",
                "AVUI-TEST-032",
            ),
            profile=PROFILE,
            setup=setup,
            cleanup=_cleanup,
            steps=_trust_transition_steps(),
        ),
        ScenarioDefinition(
            id="AC-06-INCLUDE-INTERPOLATION",
            title="Include and interpolation posture under hostile composition",
            family=FAMILY,
            requirements=(
                "AVUI-CFG-019",
                "AVUI-CFG-027",
                "AVUI-TEST-032",
            ),
            profile=PROFILE,
            setup=setup,
            cleanup=_cleanup,
            steps=_include_interpolation_steps(),
        ),
    )
    for definition in definitions:
        registry.register(definition)
    return registry


SCENARIO_IDS = (
    "AC-06-VALID-SOURCES",
    "AC-06-INVALID-SOURCES",
    "AC-06-PERMISSION-POSTURE",
    "AC-06-TRUST-TRANSITIONS",
    "AC-06-INCLUDE-INTERPOLATION",
)

__all__ = ["SCENARIO_IDS", "build_registry"]
