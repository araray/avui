"""AC-08 scenario definitions: hostile manifests and hostile output.

Evidence-only scope (B07 contract): production defects discovered here are
recorded as pinned observables and routed to the owning subsystem in the
handoff; this pack never modifies production code.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from framework.registry import ScenarioDefinition, ScenarioRegistry, Step
from framework.runner import ScenarioContext

from . import fixtures
from .runtime_invoker import cpp_cli, invoke, python_cli

FAMILY = "AC-SEC"
PROFILE = "TP-HEADLESS-80x24"


class _Workspace:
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


def _run(implementation: str, argv: list[str], workspace: _Workspace, **kwargs: Any):
    return invoke(
        [_cli(implementation)] + argv,
        cwd=workspace.root,
        state_dir=workspace.state_dir,
        **kwargs,
    )


def _report(invocation) -> dict[str, Any] | None:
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


def _codes(invocation) -> list[str]:
    report = _report(invocation)
    if report is None:
        return []
    return sorted(
        {
            item["code"]
            for item in report.get("diagnostics", ())
            if isinstance(item, dict) and isinstance(item.get("code"), str)
        }
    )


def _setup(context: ScenarioContext) -> None:
    root = Path(tempfile.mkdtemp(prefix="ac08-"))
    workspace = _Workspace(root)
    for name, template in (
        ("shell.yaml", fixtures.SHELL_MANIFEST),
        ("exec.yaml", fixtures.EXEC_MANIFEST),
        ("hostile-text.yaml", fixtures.HOSTILE_TEXT_LABEL),
    ):
        workspace.write(name, template.replace("@MARKER@", str(workspace.marker)))
    state = context.adapters("state")
    state["workspace"] = workspace
    state["implementation"] = context.adapters("implementation")


def _cleanup(context: ScenarioContext) -> None:
    workspace: _Workspace | None = context.adapters("state").get("workspace")
    if workspace is not None:
        shutil.rmtree(workspace.root, ignore_errors=True)


def _workspace(context: ScenarioContext) -> _Workspace:
    return context.adapters("state")["workspace"]


def _implementation(context: ScenarioContext) -> str:
    return context.adapters("state")["implementation"]


# --- AC-08-HOSTILE-MANIFEST --------------------------------------------------


def _hostile_manifest_steps() -> tuple[Step, ...]:
    def shell_stance_matrix(context: ScenarioContext) -> None:
        """The shell escape hatch across stances (AVUI-CFG-002/AVUI-CLI-009).

        Under the default inspect-only tooling stance the shell declaration
        is rejected; under an explicit restricted grant it is additionally a
        trust fault; under a trusted grant the profile capability gate still
        denies ``process.shell`` (trust is not omnipotence); and ``--no-shell``
        makes the declaration a validation error regardless of grants.
        """

        workspace = _workspace(context)
        rows: dict[str, dict[str, Any]] = {}
        for label, extra in (
            ("default", []),
            ("restricted", ["--trust", "restricted"]),
            ("trusted", ["--trust", "trusted"]),
            ("no-shell-trusted", ["--trust", "trusted", "--no-shell"]),
        ):
            invocation = _run(
                _implementation(context),
                ["validate", "shell.yaml", *extra, "--format", "json"],
                workspace,
            )
            codes = _codes(invocation)
            rows[label] = {
                "exit": invocation.exit_code,
                "capability-denied": "AVC-SECURITY-CAPABILITY" in codes,
                "trust-fault": "AVC-SECURITY-TRUST" in codes,
                "shell-refused": "AVC-SECURITY-SHELL" in codes,
            }
        context.assert_equal(
            "ac08.manifest.shell-stance-matrix",
            {
                "default": {
                    "exit": 1,
                    "capability-denied": True,
                    "trust-fault": False,
                    "shell-refused": False,
                },
                "restricted": {
                    "exit": 1,
                    "capability-denied": True,
                    "trust-fault": True,
                    "shell-refused": False,
                },
                "trusted": {
                    "exit": 1,
                    "capability-denied": True,
                    "trust-fault": False,
                    "shell-refused": False,
                },
                "no-shell-trusted": {
                    "exit": 1,
                    "capability-denied": True,
                    "trust-fault": False,
                    "shell-refused": True,
                },
            },
            rows,
        )
        context.assert_equal(
            "ac08.manifest.shell-never-executes",
            True,
            workspace.marker_absent(),
        )

    def corpus_shell_fixture(context: ScenarioContext) -> None:
        """The committed B06-S2 shell+inline-secret fixture, verbatim."""

        workspace = _workspace(context)
        fixture_path = fixtures.hostile_fixture(fixtures.SHELL_AND_INLINE_SECRET)
        invocation = _run(
            _implementation(context),
            ["validate", str(fixture_path), "--format", "json"],
            workspace,
        )
        report = _report(invocation)
        classification = (report or {}).get("classification") or {}
        combined = invocation.text + invocation.error_text
        context.assert_equal(
            "ac08.manifest.corpus-shell-fixture",
            {
                "exit": 1,
                "shell-refused": True,
                "shell-lint": True,
                "secret-lint": True,
                "executable": True,
                "credential-leaked": False,
            },
            {
                "exit": invocation.exit_code,
                "shell-refused": "AVC-SECURITY-SHELL" in _codes(invocation),
                "shell-lint": "AVL-COMMAND-SHELL" in _codes(invocation),
                "secret-lint": "AVL-SECRET-INLINE" in _codes(invocation),
                "executable": classification.get("executable_artifact"),
                "credential-leaked": fixtures.INLINE_CREDENTIAL in combined,
            },
        )

    def runtime_refuses_without_grant(context: ScenarioContext) -> None:
        """Hostile manifests through the runtime entries, not just tools."""

        workspace = _workspace(context)
        safe = _run(
            _implementation(context),
            ["run", "shell.yaml", "--safe-mode"],
            workspace,
        )
        plain = _run(
            _implementation(context),
            ["run", "shell.yaml"],
            workspace,
            timeout_s=30,
        )
        context.assert_equal(
            "ac08.manifest.runtime-safe-mode-refuses",
            1,
            safe.exit_code,
        )
        context.assert_equal(
            "ac08.manifest.runtime-untrusted-run-refuses",
            1,
            plain.exit_code,
        )
        context.assert_equal(
            "ac08.manifest.runtime-never-executes",
            True,
            workspace.marker_absent(),
        )

    return (
        Step(id="shell-stance-matrix", run=shell_stance_matrix),
        Step(id="corpus-shell-fixture", run=corpus_shell_fixture),
        Step(id="runtime-refuses-without-grant", run=runtime_refuses_without_grant),
    )


# --- AC-08-BOUNDED-INPUTS ----------------------------------------------------


def _bounded_inputs_steps() -> tuple[Step, ...]:
    def oversize_fixtures_bounded(context: ScenarioContext) -> None:
        workspace = _workspace(context)
        observed: dict[str, Any] = {}
        for name in (fixtures.ALIAS_BOMB, fixtures.DEEP_NESTING):
            path = fixtures.hostile_fixture(name)
            invocation = _run(
                _implementation(context),
                ["validate", str(path), "--format", "json"],
                workspace,
                timeout_s=120,
            )
            observed[name] = {
                "exit": invocation.exit_code,
                "bounded": "AVC-SOURCE-LIMIT" in _codes(invocation),
            }
        context.assert_equal(
            "ac08.bounded.oversize-fixtures",
            {
                name: {"exit": 1, "bounded": True}
                for name in (fixtures.ALIAS_BOMB, fixtures.DEEP_NESTING)
            },
            observed,
        )

    def corpus_reference_intact(context: ScenarioContext) -> None:
        """The B06-S2 corpus this pack builds on is present and indexed.

        Reference check only: the corpus itself is executed by
        ``python/tests/test_security_corpus.py``; duplicating its probes here
        would rebuild owned evidence.
        """

        document = json.loads(fixtures.CORPUS_PATH.read_text(encoding="utf-8"))
        cases = {case["id"] for case in document["cases"]}
        referenced = {
            "sec004-alias-amplification",
            "sec004-depth-flood",
            "sec003-terminal-escape-stripping",
            "sec006-secret-sinks",
        }
        context.assert_equal(
            "ac08.bounded.corpus-reference",
            {"schema": "avui.hostile-security-corpus/v1", "cases-present": True},
            {
                "schema": document.get("schema"),
                "cases-present": referenced.issubset(cases),
            },
        )

    return (
        Step(id="oversize-fixtures-bounded", run=oversize_fixtures_bounded),
        Step(id="corpus-reference-intact", run=corpus_reference_intact),
    )


# --- AC-08-HOSTILE-OUTPUT ----------------------------------------------------


def _hostile_output_steps() -> tuple[Step, ...]:
    def tooling_output_is_inert(context: ScenarioContext) -> None:
        """No escape byte reaches tooling stdout/stderr for hostile docs."""

        workspace = _workspace(context)
        observed: dict[str, Any] = {}
        for label, argv in (
            ("validate", ["validate", "hostile-text.yaml", "--format", "json"]),
            ("inspect", ["inspect", "hostile-text.yaml", "--format", "json"]),
            ("validate-shell", ["validate", "shell.yaml", "--format", "json"]),
        ):
            invocation = _run(_implementation(context), argv, workspace)
            observed[label] = {
                "exit": invocation.exit_code,
                "escape-free": not invocation.has_ansi_escape,
            }
        context.assert_equal(
            "ac08.output.tooling-inert",
            {
                "validate": {"exit": 0, "escape-free": True},
                "inspect": {"exit": 0, "escape-free": True},
                "validate-shell": {"exit": 1, "escape-free": True},
            },
            observed,
        )

    def defect_pinned_osc_passthrough(context: ScenarioContext) -> None:
        """Documented defect, recorded as today's observable.

        AVUI-TXT-006 requires OSC sequences to always be stripped and never
        interpreted. Today the render-once plain-text path of BOTH
        realizations emits document label text verbatim: the frame carries
        the raw CSI/OSC/DCS bytes. The assertion pins the current observable
        (escape bytes present) so a render-path repair flips it and forces
        this record to be updated. Routed to the rendering owners in the
        handoff; not fixed in this evidence branch.
        """

        workspace = _workspace(context)
        invocation = _run(
            _implementation(context),
            ["run", "hostile-text.yaml", "--render-once"],
            workspace,
            timeout_s=30,
        )
        payload = invocation.text
        observed = {
            "exit": invocation.exit_code,
            "osc-title-present": "\x1b]0;pwned-title\x07" in payload,
            "csi-sgr-present": "\x1b[31m" in payload,
        }
        context.assert_equal(
            "ac08.output.defect-pinned-osc-passthrough",
            {
                "exit": 0,
                "osc-title-present": True,
                "csi-sgr-present": True,
            },
            observed,
        )

    def secret_redaction_at_tooling_surface(context: ScenarioContext) -> None:
        """Secret-shaped values at the tooling surface, per realization.

        Documented divergence, pinned as today's observable: the Python
        realization redacts the inline credential (``[REDACTED]``) in the
        inspect report; the C++ realization echoes the raw document —
        credential included — in its inspect output. Exit codes agree
        (content failure). The pin flips when the C++ inspect surface gains
        redaction per AVUI-DAT-040/AVUI-SEC-006. Routed to the config/CLI
        owners in the handoff.
        """

        workspace = _workspace(context)
        implementation = _implementation(context)
        fixture_path = fixtures.hostile_fixture(fixtures.SHELL_AND_INLINE_SECRET)
        combined = ""
        exits: dict[str, int | str] = {}
        for label, argv in (
            ("validate", ["validate", str(fixture_path), "--format", "json"]),
            ("inspect", ["inspect", str(fixture_path), "--format", "json"]),
        ):
            invocation = _run(implementation, argv, workspace)
            exits[label] = invocation.exit_code
            combined += invocation.text + invocation.error_text
        leaked = fixtures.INLINE_CREDENTIAL in combined
        if implementation == "python":
            expected = {
                "exits": {"validate": 1, "inspect": 1},
                "credential-leaked": False,
            }
        else:
            expected = {
                "exits": {"validate": 1, "inspect": 1},
                "credential-leaked": True,
            }
        context.assert_equal(
            "ac08.output.secret-redaction-pinned",
            expected,
            {"exits": exits, "credential-leaked": leaked},
        )

    return (
        Step(id="tooling-output-is-inert", run=tooling_output_is_inert),
        Step(id="defect-pinned-osc-passthrough", run=defect_pinned_osc_passthrough),
        Step(id="secret-redaction-at-tooling-surface", run=secret_redaction_at_tooling_surface),
    )


# --- AC-08-NO-EXECUTION-INSPECT ----------------------------------------------


def _no_execution_steps() -> tuple[Step, ...]:
    def tooling_sweep_never_executes(context: ScenarioContext) -> None:
        """Every inert entry point leaves the command provider unexecuted.

        The positive control for the marker mechanism is the data-layer
        suite ``python/tests/test_data_command_provider.py::
        test_real_command_runs_off_writer_through_manager_and_parser``,
        which executes the same argv provider for real; this scenario only
        proves the inspect-only posture never does.
        """

        workspace = _workspace(context)
        implementation = _implementation(context)
        observed: dict[str, Any] = {}
        sweeps = (
            ("validate", ["validate", "exec.yaml"]),
            ("check", ["check", "exec.yaml"]),
            ("inspect", ["inspect", "exec.yaml"]),
            ("explain-layout", ["explain-layout", "exec.yaml"]),
            ("normalize", ["config", "normalize", "exec.yaml", "--format", "json"]),
            ("doctor", ["doctor"]),
            ("schema", ["schema", "--kind", "app"]),
            ("version", ["version", "--format", "json"]),
        )
        for label, argv in sweeps:
            invocation = _run(implementation, argv, workspace)
            observed[label] = {
                "exit": invocation.exit_code,
                "marker": workspace.marker_absent(),
            }
        expected_exits = {
            "validate": 0,
            "check": 0,
            "inspect": 0,
            "explain-layout": 0,
            "normalize": 0,
            "doctor": 0,
            "schema": 0,
            "version": 0,
        }
        context.assert_equal(
            "ac08.no-execution.tooling-sweep-exits",
            expected_exits,
            {label: row["exit"] for label, row in observed.items()},
        )
        context.assert_equal(
            "ac08.no-execution.marker-never-created",
            True,
            all(row["marker"] for row in observed.values()),
        )

    def positive_control_reference_exists(context: ScenarioContext) -> None:
        suite = (
            fixtures.REPO_ROOT
            / "python"
            / "tests"
            / "test_data_command_provider.py"
        )
        text = suite.read_text(encoding="utf-8") if suite.is_file() else ""
        context.assert_equal(
            "ac08.no-execution.positive-control-reference",
            True,
            "test_real_command_runs_off_writer_through_manager_and_parser" in text,
        )

    return (
        Step(id="tooling-sweep-never-executes", run=tooling_sweep_never_executes),
        Step(id="positive-control-reference-exists", run=positive_control_reference_exists),
    )


def build_registry() -> ScenarioRegistry:
    registry = ScenarioRegistry()
    definitions = (
        ScenarioDefinition(
            id="AC-08-HOSTILE-MANIFEST",
            title="shell:true manifests rejected across stances without execution",
            family=FAMILY,
            requirements=(
                "AVUI-CFG-002",
                "AVUI-CLI-009",
                "AVUI-SEC-002",
                "AVUI-SEC-012",
                "AVUI-TEST-032",
            ),
            profile=PROFILE,
            setup=_setup,
            cleanup=_cleanup,
            steps=_hostile_manifest_steps(),
        ),
        ScenarioDefinition(
            id="AC-08-BOUNDED-INPUTS",
            title="Oversize declarative inputs hit typed source limits",
            family=FAMILY,
            requirements=("AVUI-SEC-004", "AVUI-TEST-032"),
            profile=PROFILE,
            setup=_setup,
            cleanup=_cleanup,
            steps=_bounded_inputs_steps(),
        ),
        ScenarioDefinition(
            id="AC-08-HOSTILE-OUTPUT",
            title="ANSI/OSC and secret-shaped values through tools and runtime",
            family=FAMILY,
            requirements=(
                "AVUI-SEC-003",
                "AVUI-SEC-006",
                "AVUI-TXT-006",
                "AVUI-DAT-040",
                "AVUI-TEST-032",
            ),
            profile=PROFILE,
            setup=_setup,
            cleanup=_cleanup,
            steps=_hostile_output_steps(),
        ),
        ScenarioDefinition(
            id="AC-08-NO-EXECUTION-INSPECT",
            title="Inspect-only posture executes nothing across all tooling",
            family=FAMILY,
            requirements=("AVUI-CFG-025", "AVUI-SEC-012", "AVUI-TEST-032"),
            profile=PROFILE,
            setup=_setup,
            cleanup=_cleanup,
            steps=_no_execution_steps(),
        ),
    )
    for definition in definitions:
        registry.register(definition)
    return registry


SCENARIO_IDS = (
    "AC-08-HOSTILE-MANIFEST",
    "AC-08-BOUNDED-INPUTS",
    "AC-08-HOSTILE-OUTPUT",
    "AC-08-NO-EXECUTION-INSPECT",
)

__all__ = ["SCENARIO_IDS", "build_registry"]
